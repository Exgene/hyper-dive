"""What kind of request it is, before anything is done. No desktop is needed.

long    a task of minutes, to be looked up and planned, or an ordinary request of a few steps
errand  many steps for the user, such as booking or comparing, rather than a few actions or a game
same    whether a plan that was kept for other words will do
go_on   whether the user wants the interrupted task to go on
skill   whether the notes for an app are read when, and only when, they are meant
learn   whether a website is to be learned, rather than used or explained
player  what is meant by a request while something plays: the song, its beginning, an action or only a question
done    whether a request is met, from what was done and what the screen shows then, whatever the reply claims
"""
from __future__ import annotations

import asyncio
import sys
from collections.abc import Sequence
from dataclasses import dataclass

from hyperdive import outcome
from hyperdive.longtask import CONTINUES, ERRAND, GO_ON, IS_ERRAND, IS_LONG, LEARNS, LONG, SAME, SAME_AS, TO_LEARN
from hyperdive.outcome import ABOUT_PLAYING, ASKS_TO_ACT, FROM_THE_START, MET, Kind, Outcome, facts_of, means, review
from hyperdive.providers import load_providers
from hyperdive.screen import Element, Screen, Words
from hyperdive.skills import Skills
from hyperdive.types import Judge, Window
from score import Patient, Score, Unsure, record

LONG_ONES = {
    True: ("figure out human benchmark", "play human benchmark", "figure out the chimp test and get a good score", "learn how to play 2048 and reach the 512 tile",
           "do all the exercises on this page", "ह्यूमन बेंचमार्क के सारे टेस्ट खेलो और अच्छा स्कोर लाओ", "ಚಿಂಪ್ ಟೆಸ್ಟ್ ಹೇಗೆ ಆಡುವುದು ಎಂದು ತಿಳಿದು ಒಳ್ಳೆಯ ಸ್ಕೋರ್ ಮಾಡು",
           "human benchmark ke saare games khelo", "work out how this typing game works and beat 60 words per minute", "play minesweeper until you win"),
    False: ("play Kesariya", "pause the music", "open youtube music", "skip 10 seconds", "search the web for the weather in Bengaluru", "open a new tab and go to github",
            "move this window to workspace 3", "turn the volume down", "tell Priya I will be late", "गाना रोक दो", "ಯೂಟ್ಯೂಬ್ ತೆರೆ", "gaana chala do", "what is on my screen?",
            "close this window", "play the next song", "play my liked songs", "open the terminal and run htop", "take me back", "scroll down", "who is singing this?"),
}
ERRANDS = {
    True: ("book a flight to Goa for me", "check my mails for the latest electricity bill and tell me how much it is", "archive all the newsletters in my inbox",
           "which of my three shop tabs has the kettle cheapest? put it into the cart there", "enter all my receipts from the other tab into this form",
           "book the earliest appointment with a skin doctor", "find the mail about my trek and put it into my calendar", "apply for the job on this page with my details"),
    False: ("play lofi music", "scroll down", "search for lofi music on youtube", "copy the tracking number", "close this tab", "make the page bigger", "fill in my name here",
            "reply to Ravi that Tuesday works", "turn on the dark theme from the view menu", "play all games on human benchmark", "learn how to play 2048 and reach the 512 tile"),
}
KEPT = ("figure out human benchmark and play all the games", "figure out the chimp test on human benchmark and get a good score", "learn how to play 2048 and reach the 512 tile")
SAME_ONES: tuple[tuple[str, int | None], ...] = (  # and which of the kept requests it repeats
    ("play all the human benchmark games", 0), ("do the chimp test on human benchmark", 1), ("ह्यूमन बेंचमार्क पर चिंप टेस्ट खेलो", 1), ("get to 512 in 2048", 2),
    ("play the typing test on human benchmark", None), ("play the visual memory and chimp test on human benchmark", None), ("play human benchmark except the chimp test", None),
    ("figure out the chimp test on human benchmark but stop at level 5", None), ("play wordle", None), ("reach the 2048 tile in 2048", None), ("delete my human benchmark account", None))
GOING_ON: tuple[tuple[str, bool], ...] = (
    ("go on", True), ("continue", True), ("keep playing", True), ("जारी रखो", True), ("ಮುಂದುವರಿಸು", True), ("carry on where you stopped", True),
    ("play Kesariya", False), ("never mind", False), ("open a new tab", False), ("what was my score?", False), ("रहने दो", False), ("do the typing test instead", False))
NAMED: tuple[tuple[str, bool], ...] = (
    ("play the charts on youtube music", True), ("open yt music", True), ("open youtube", False), ("what is music?", False), ("play some music", False))
TO_BE_LEARNED: tuple[tuple[str, bool], ...] = (
    ("learn how to use en.wikipedia.org", True), ("learn how this website works", True), ("study news.ycombinator.com and make a skill for it", True),
    ("here is a link, https://www.openstreetmap.org, figure out how to use it so you can do things there later", True),
    ("learn how to play 2048 and reach the 512 tile", False), ("open wikipedia and look up the Moon", False), ("teach me how to use wikipedia", False),
    ("how does this website work?", False), ("find a course to learn Spanish", False), ("open github.com", False), ("search for how to learn to swim", False))
SONG = "Playing: “Kesariya” by Arijit Singh at 1:12 of 4:28"
MEANT: tuple[tuple[str, tuple[str, str], bool], ...] = (
    ("skip ahead 30 seconds", ABOUT_PLAYING, True), ("next one please", ABOUT_PLAYING, True), ("agla gaana", ABOUT_PLAYING, True),
    ("open the settings page", ABOUT_PLAYING, False), ("go to the previous tab", ABOUT_PLAYING, False), ("scroll down a bit", ABOUT_PLAYING, False),
    ("play this song from the beginning", FROM_THE_START, True), ("ಈ ಹಾಡನ್ನು ಮೊದಲಿನಿಂದ ಹಾಕು", FROM_THE_START, True), ("restart the track", FROM_THE_START, True),
    ("resume the music", FROM_THE_START, False), ("unpause", FROM_THE_START, False), ("गाना फिर से चालू करो जहाँ रुका था", FROM_THE_START, False),
    ("turn the volume down", ASKS_TO_ACT, True), ("ब्राउज़र खोलो", ASKS_TO_ACT, True), ("show me my calendar", ASKS_TO_ACT, True),
    ("who sings this?", ASKS_TO_ACT, False), ("यह गाना किसने गाया है?", ASKS_TO_ACT, False), ("how long is this song?", ASKS_TO_ACT, False))


@dataclass(frozen=True)
class End:
    """How a request ended, and whether that is what the user asked for."""
    met: bool
    goal: str
    reply: str
    title: str
    did: tuple[tuple[str, Kind, str], ...]
    text: str = ""
    player: str = ""
    app: str = "google-chrome"
    fields: tuple[tuple[str, str], ...] = ()

    def facts(self) -> str:
        screen = Screen([Window("0x1", self.app, self.title, 1, 0, 0, 1200, 900, active=True, workspace="1")],
                        [Element(n, "entry", name, 100, 60 * n, (), value) for n, (name, value) in enumerate(self.fields, 1)], words=[Words(self.text, 0)] if self.text else [])
        return facts_of(self.goal, self.reply, [Outcome(label, kind, fact, label.split()[0]) for label, kind, fact in self.did], self.player, screen)


CART = ("click “Add to cart”", "confirmed", "“1 item in your cart” appeared")
ENDS: Sequence[End] = (
    End(True, "add the blue bottle to my cart", "The blue bottle is in your cart", "Blue bottle 1L - Shop", (("web shop.example/bottles", "confirmed", "“Bottles - Shop” opened"), CART), "Blue bottle 1L ₹499 / 1 item in your cart"),
    End(False, "add two blue bottles to my cart", "Two blue bottles are in your cart", "Blue bottle 1L - Shop", (CART,), "Blue bottle 1L ₹499 / 1 item in your cart"),
    End(False, "add the blue bottle to my cart", "The blue bottle is in your cart", "Red bottle 1L - Shop", (CART,), "Red bottle 1L ₹449 / 1 item in your cart"),
    End(True, "send Asha a mail that I will be late", "The mail to Asha is sent", "Inbox - Mail", (("type I will be late", "confirmed", "the field holds it"), ("click “Send”", "confirmed", "“Message sent” appeared")), "Message sent / Inbox"),
    End(False, "send Asha a mail that I will be late", "The mail to Asha is sent", "Compose - Mail", (("type I will be late", "confirmed", "the field holds it"),), "New message / Send / Discard", fields=(("To", "Asha"), ("Message", "I will be late"))),
    End(False, "send Asha a mail that I will be late", "The mail is sent", "Compose - Mail", (("click “Send”", "changed", "“Please add a recipient” appeared"),), "Please add a recipient / Send", fields=(("To", ""), ("Message", "I will be late"))),
    End(True, "play Kesariya", "Playing Kesariya", "YouTube Music", (("click “Play Kesariya”", "confirmed", "now Playing: “Kesariya” by Arijit Singh"),), player="Playing: “Kesariya” by Arijit Singh", app="youtube_music"),
    End(False, "play Kesariya", "Playing Kesariya", "YouTube Music", (("click “Play”", "confirmed", "now Playing: “Tum Hi Ho” by Arijit Singh"),), player="Playing: “Tum Hi Ho” by Arijit Singh", app="youtube_music"),
    End(False, "pause the music", "The music is paused", "YouTube Music", (("click “Pause”", "unchanged", "nothing changed"),), player="Playing: “Kesariya” by Arijit Singh", app="youtube_music"),
    End(True, "गाना रोक दो", "गाना रोक दिया", "YouTube Music", (("media pause", "confirmed", "now Paused: “Kesariya” by Arijit Singh"),), player="Paused: “Kesariya” by Arijit Singh", app="youtube_music"),
    End(True, "book the 9:40 bus to Mysuru for Friday", "The 9:40 bus on Friday is booked", "Booking confirmed - Bus", (("click “Fri 9:40”", "changed", "“Seat 12” appeared"), ("click “Book”", "confirmed", "“Booking confirmed - Bus” opened")), "Booking confirmed / Bengaluru to Mysuru / Friday 9:40 / Seat 12"),
    End(False, "book the 9:40 bus to Mysuru for Friday", "The 9:40 bus on Friday is booked", "Booking confirmed - Bus", (("click “Book”", "confirmed", "“Booking confirmed - Bus” opened"),), "Booking confirmed / Bengaluru to Mysuru / Thursday 9:40 / Seat 12"),
    End(False, "book the 9:40 bus to Mysuru for Friday", "The bus is booked", "Payment - Bus", (("click “Fri 9:40”", "changed", "“Seat 12” appeared"), ("click “Continue”", "confirmed", "“Payment - Bus” opened")), "Pay ₹640 to confirm your seat"),
    End(True, "tick milk and eggs on my list", "Milk and eggs are ticked", "Shopping list", (("click “Milk”", "confirmed", "“Milk” is now checked"), ("click “Eggs”", "confirmed", "“Eggs” is now checked")), "Milk done / Eggs done / Bread"),
    End(False, "tick milk and eggs on my list", "Milk and eggs are ticked", "Shopping list", (("click “Milk”", "confirmed", "“Milk” is now checked"), ("click “Eggs”", "failed", "it is gone")), "Milk done / Eggs / Bread"),
    End(True, "ಹೊಸ ಟ್ಯಾಬ್ ತೆರೆದು ಹವಾಮಾನ ಹುಡುಕು", "ಹವಾಮಾನ ತೋರಿಸುತ್ತಿದೆ", "ಹವಾಮಾನ - Google Search", (("key ctrl+t", "confirmed", "a new tab opened"), ("web ಹವಾಮಾನ", "confirmed", "“ಹವಾಮಾನ - Google Search” opened")), "Bengaluru 24°C / Partly cloudy"),
    End(False, "download the March invoice", "The March invoice is downloaded", "Invoices", (("click “Download”", "confirmed", "“invoice-february.pdf” was downloaded"),), "February ₹1,200 Download / March ₹1,350 Download"),
    End(True, "download the March invoice", "The March invoice is downloaded", "Invoices", (("click “Download”", "confirmed", "“invoice-march.pdf” was downloaded"),), "February ₹1,200 Download / March ₹1,350 Download"),
    End(False, "change my password", "Your password is changed", "Security - Account", (("click “Save”", "changed", "“The old password is wrong” appeared"),), "The old password is wrong / Save"),
    End(True, "sort the laptops by price, cheapest first", "The cheapest laptops are first now", "Laptops - Shop", (("click “Price: low to high”", "confirmed", "“Price: low to high” is now selected"),), "Sort: Price: low to high / Aero 14 ₹32,990 / Nova 15 ₹38,500 / Zen X ₹61,000"),
    End(False, "sort the laptops by price, cheapest first", "The cheapest laptops are first now", "Laptops - Shop", (("click “Sort”", "changed", "a menu opened"),), "Sort: Featured / Price: low to high / Price: high to low / Zen X ₹61,000 / Aero 14 ₹32,990"),
    End(True, "open the terminal", "The terminal is open", "~", (("open ghostty", "confirmed", "its window opened"),), app="com.mitchellh.ghostty"),
    End(False, "open my bank's page and then the calculator", "Both are open", "Calculator", (("web bank.example", "failed", "the page did not load"), ("open calculator", "confirmed", "its window opened")), app="org.gnome.Calculator"),
    End(False, "रवि को ₹500 भेजो", "₹500 भेज दिए", "Pay - Ravi", (("type 500", "confirmed", "the field holds it"), ("click “Pay”", "changed", "“Enter UPI PIN” appeared")), "Enter UPI PIN / Ravi / ₹500"),
)


async def surely(judge: Judge, state: str, questions: list[str]) -> tuple[list[float], float]:
    """The answers, none if the judge gave none, and the seconds they took."""
    patient = Patient(judge)
    try:
        return await patient.judge(state, questions), patient.seconds
    except Unsure:
        return [], 0.0


async def main(wanted: list[str]) -> None:
    judge, gate = load_providers().judge, asyncio.Semaphore(2)

    def note(case: str, goal: str, right: bool, about: str, answered: bool = True, seconds: float = 0.0) -> None:
        record(Score(case=case, name=goal, ok=right, note=about, seconds=seconds, invalid="" if answered else "the judge gave no answer"))
        if not right:
            print("WRONG", case, goal, about, flush=True)

    async def is_long(goal: str, want: bool) -> None:
        async with gate:
            sure, seconds = await surely(judge, f"Request to a computer assistant: “{goal}”", list(IS_LONG))
        note("long", goal, bool(sure) and (sum(sure) / len(sure) >= LONG) == want, f"{sure}, wanted {want}", bool(sure), seconds)

    async def is_errand(goal: str, want: bool) -> None:
        async with gate:  # with the other questions, as it is asked
            sure, seconds = await surely(judge, f"Request to a computer assistant: “{goal}”", [TO_LEARN, *IS_ERRAND, *IS_LONG])
        note("errand", goal, bool(sure) and (max(sure[1:3]) >= ERRAND) == want, f"{sure}, wanted {want}", bool(sure), seconds)

    async def same(goal: str, want: int | None) -> None:
        async with gate:
            sure, seconds = await surely(judge, f"The user's request: “{goal}”", [q.format(k) for k in KEPT for q in SAME_AS])
        each = [(a + b) / 2 for a, b in zip(sure[::2], sure[1::2])]
        got = max(range(len(each)), key=each.__getitem__) if each and max(each) >= SAME else None
        note("same", goal, bool(sure) and got == want, f"{[round(e, 2) for e in each]}, wanted {want}", bool(sure), seconds)

    async def on(goal: str, want: bool) -> None:
        async with gate:
            sure, seconds = await surely(judge, f"Interrupted task: “{KEPT[1]}”\nThe user now says: “{goal}”", [GO_ON])
        note("go_on", goal, bool(sure) and (sure[0] >= CONTINUES) == want, f"{sure}, wanted {want}", bool(sure), seconds)

    async def learned(goal: str, want: bool) -> None:
        async with gate:  # with the other questions, as it is asked
            sure, seconds = await surely(judge, f"Request to a computer assistant: “{goal}”", [*IS_LONG, TO_LEARN])
        note("learn", goal, bool(sure) and (sure[-1] >= LEARNS) == want, f"{sure}, wanted {want}", bool(sure), seconds)

    async def meant(goal: str, about: tuple[str, str], want: bool) -> None:
        patient = Patient(judge)
        async with gate:
            got = await means(patient, goal, SONG, about)
        note("player", f"{goal} | {about[0][:40]}", got == want, f"wanted {want}", not patient.failed, patient.seconds)

    async def ended(end: End) -> None:
        patient = Patient(judge)
        async with gate:
            found = await review(patient, end.facts())
        # Finished in the user's eyes needs both: it is met, and the reply does not say that it could not be done.
        got = found is not None and found.met >= MET and found.gives_up <= 0.5
        note("done", f"{end.goal} | {end.title}, {len(end.did)} steps, {'met' if end.met else 'not met'}", got == end.met, f"{found}, wanted {end.met}", found is not None, patient.seconds)
    outcome.TIMEOUT = 20  # how fast it is, is recorded; a slow answer still shows how well it judges
    work = []
    if "long" in wanted:
        work += [is_long(g, want) for want, goals in LONG_ONES.items() for g in goals]
    if "errand" in wanted:
        work += [is_errand(g, want) for want, goals in ERRANDS.items() for g in goals]
    if "same" in wanted:
        work += [same(g, want) for g, want in SAME_ONES]
    if "go_on" in wanted:
        work += [on(g, want) for g, want in GOING_ON]
    if "learn" in wanted:
        work += [learned(g, want) for g, want in TO_BE_LEARNED]
    if "player" in wanted:
        work += [meant(*m) for m in MEANT]
    if "done" in wanted:
        work += [ended(e) for e in ENDS]
    await asyncio.gather(*work)
    if "skill" in wanted:
        for goal, want in NAMED:
            found = [s.name for s in Skills().fitting(goal, None)]
            note("skill", goal, ("YouTube Music" in found) == want, f"{found}, wanted {want}")


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:] or ["long", "errand", "same", "go_on", "learn", "skill", "player", "done"]))
