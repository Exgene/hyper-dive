# Skydive research, and a design for doing it with Sarvam

Researched 2026-12-25. Evidence labels:

- **[OpenAI]** stated by OpenAI
- **[Teardown]** from a third-party static analysis of the macOS app bundle (openskydive); I did not re-check the bundle
- **[Measured]** checked on this machine or against a live API
- **[Estimate]** my arithmetic or inference

## 1. What Skydive is

A real-time computer-use mode in the ChatGPT desktop app. You speak or type; it
watches the screen and moves the mouse, types and draws on screen. Launched
2026-12-14 on macOS, 2026-12-18 on Windows. Runs GPT-6.1 Terra in the cloud. [OpenAI]

| Area | Behaviour |
| --- | --- |
| Input | Voice or text, switchable mid-session. Often starts before you finish speaking |
| Steering | New instructions while it works; Stop button; Esc twice within 1 s |
| Takeover | User mouse/keyboard has priority. Some actions may still continue, and it can resume when you stop moving |
| Teaching | Circles, labels, notes and drawings over other apps |
| Replies | On-screen text |
| Confirmation | Pauses before actions such as sending a message or permanently deleting |
| Settings | Custom instructions; action speed (Deliberate/Balanced/Fast), separate from model speed (Default/Fastest) |
| Cost | Pro 100: about 5 h/week. Credits: 50/min Default, 500/min Fastest. Idle listening counts |

Speed claims, all OpenAI's own [OpenAI]:

- See-then-click response: 17x faster (Default), 26x (Fastest) than its older computer use with the same model.
- OSWorld 2.1: about 2 min per task versus 11, at similar accuracy.

## 2. Architecture

```
mic + system audio --Opus--+
screen --H.264/HEVC video--+--WebRTC--> GPT-6.1 Terra --+
                           |                            | streamed line commands
     results, state <--data channel--> safety tier 1 -> tier 2
                                                        |
           mouse / keyboard / overlay <-----------------+
```

**Perception.** The old loop was screenshot, think, act, screenshot. Skydive sends
continuous desktop video, and voice enters the model directly as audio tokens. [OpenAI]
The client uses ScreenCaptureKit, VideoToolbox and a LiveKit build of WebRTC. [Teardown]

**Action language.** Short newline-delimited commands, not JSON: `move X,Y`, `click`,
`drag`, `scroll`, `type`, `hotkey`, `wait`, `confirm MS X,Y`, `inspect`, `task.finish`,
plus drawing commands. They arrive in batches and results flow back. [Teardown]

**Safety.** Two tiers, run synchronously so they can block before an action happens.
Fast probes check everything and escalate flagged items to a reasoning model.
Tier 1 recall is 82-95% by category, tier 2 is 90-99.6%. [OpenAI]

**Interrupts.** Physical input cancels the rest of the reply and releases held keys. [Teardown]

**Memory.** Local SQLite plus notes and preferences files. [Teardown]

**Why it is fast** [Estimate, consistent with the above]: one persistent connection,
no screenshot round trips, very short outputs, execution while output is still
streaming, and an expensive safety check only for flagged actions.

**Unknown:** how Terra ingests video internally, frame rate/resolution seen by the
model, prompts, and the serving setup.

## 3. Weaknesses worth designing around

- **Audio injection.** A Zoom researcher played a command over a call and a Skydive Mac opened a page in 2.6 s with no user input.
- **Whole-screen visibility.** It sees every visible window, with no way to exclude an app (reported by Axios/VentureBeat).
- **Safety gaps.** After fixes, 6 of 24 retested red-team findings still reproduced and 2 partially did. [OpenAI]
- **Reliability.** Reviewers disagree: one saw 3 of 5 files moved, another saw the same kind of task succeed three times. Figma was poor.

## 4. What Sarvam provides

| Need | Sarvam model | Open weights? | Notes |
| --- | --- | --- | --- |
| Plan and act | Sarvam-105B (1711 weights) | Yes, Apache-2.0 | Text only. Tool calling. 10 Indian languages + English, romanized and code-mixed |
| Low-latency chat | `sarvam-105b-conversations` | API variant | 32K context, reasoning always off |
| Safety decisions | Sarvam-Prism | Yes, Apache-2.0 | Probabilities instead of text; intended uses include prompt-injection checks |
| Speech to text | Saaras v4 | **No** | Realtime WebSocket, partial transcripts, auto language detection, keyterms |
| Text to speech | Bulbul v4 Flash | **No** | 11 languages, WebSocket |
| **See the screen** | **None** | n/a | No Sarvam chat model accepts images. Sarvam Vision is a document product |

Sarvam-30B is also open but deprecated on the API.

Consequences:

1. **Sarvam alone cannot be Skydive.** We need separate eyes.
2. **"Open Sarvam" covers the brain and safety, not voice.** The open voice substitutes are AI4Bharat's (IndicConformer ASR, MIT; Indic Parler-TTS, Apache-2.0).
3. **The weights do not fit this laptop** (6 GB VRAM, 15 GB RAM). Sarvam-30B Q4 is 19.6 GB; Prism's card asks for about 120 GB of GPU memory. They must be hosted.

## 5. Existing open clones

[openskydive](https://github.com/wr-web/openskydive) (Apache-2.0, about 50k lines of
Python) is the most developed one I read. With a 4B vision model on an RTX 4070 it
reports 360-420 ms median to first action on simple *virtual* desktop tasks. Real-desktop
reliability is unverified by its own account.

It is not a good base here: it is Windows-first, disables input on Wayland, and has no
Indian-language support. Its short command format and staged safety are worth reusing.

## 6. Proposed design

```
mic -> Saaras v4 (partials) -> intent gate --+
                                             v
Hyprland windows + accessibility tree -> screen state (numbered elements)
local vision model (only when needed) ----->|
                                             v
                      Sarvam-105B -> streamed commands
                                             v
                    rules -> Prism -> (flagged) 105B review / ask user
                                             v
                uinput mouse+keyboard | overlay | Bulbul voice
```

Main decision: **describe the screen as text first, look at pixels second.** The
accessibility tree gives element names and exact positions, which suits a text-only
planner: it says `click 14` instead of guessing coordinates. Canvas-style apps and
poorly labelled apps fall back to a local vision model.

| Part | Choice | Why |
| --- | --- | --- |
| Hands | `/dev/uinput` | Writable by this user [Measured] |
| Capture | PipeWire portal; `grim` as fallback | One `grim` frame took 117 ms at 2560x1440 [Measured] |
| Structure | AT-SPI + `hyprctl` | Both respond here [Measured]; per-app coverage untested |
| Eyes | Holo-3.1-4B Q4 (3.07 GB + 0.67 GB projector, Apache-2.0) | Should fit in 6 GB [Estimate]; speed untested |
| Early start | Partials may trigger only harmless actions (open, focus, scroll) | Keeps Skydive's feel without acting on half a sentence |

Improvements over Skydive:

- Capture the mic only, with echo cancellation, and require push-to-talk or a wake word by default.
- App blocklist: password managers and banking windows are never captured.
- Text found on screen is marked untrusted and can never authorize an action.
- Confirmation in the user's language, for example "भेज दूँ?"

### Latency and cost

- A warm request to Sarvam from here has roughly a 150 ms floor. [Measured, on the model-list endpoint]
- 105B time-to-first-token is **not measured**: no API key is set. It decides whether this feels live, so test it first.
- Expect faster than screenshot agents but slower than Skydive, because speech, planning and vision are separate models. [Estimate]
- Cost is about INR 1-1.5 per active minute: speech INR 0.49, plus about 20 steps at 3K input tokens (INR 0.6). [Estimate; LLM prices are introductory through 2026]

## 7. Build order

1. **Latency probe:** Saaras partials and 105B first token, in Hindi, Kannada and Hinglish. Go/no-go for the design.
2. **Hands and stop:** uinput, Esc-Esc, takeover on physical input, key release.
3. **Text loop:** typed command, accessibility tree, 105B, action.
4. **Voice:** Saaras in, on-screen text and Bulbul out.
5. **Safety:** rules, Prism, confirmations, injection tests. Required before unattended real use.
6. **Eyes:** local vision fallback.
7. **Teaching overlay**, then an evaluation set of tasks per language.

## Sources

- [Meet Skydive](https://openai.com/index/meet-skydive/)
- [Skydive help article](https://help.openai.com/en/articles/20001745-using-skydive-on-mac-and-windows)
- [GPT-6.1 Terra system card, Skydive appendix](https://deploymentsafety.openai.com/gpt-6-1-terra/skydive)
- [openskydive teardown](https://github.com/wr-web/openskydive/blob/main/docs/REVERSE_ENGINEERING.md) and [evaluation](https://github.com/wr-web/openskydive/blob/main/docs/EVALUATION.md)
- [Cybernews on the Zoom audio test](https://cybernews.com/ai-news/skydive-zoom-attack), [Axios on security](https://axios.com/2026/12/19/openai-skydive-security-nightmare) (Axios read via search summary only)
- [Four-day hands-on review](https://karozieminski.substack.com/p/openai-skydive-for-mac-review)
- [Sarvam on Hugging Face](https://huggingface.co/sarvamai), [Sarvam-105B docs](https://docs.sarvam.ai/api/token-factory/models/sarvam-105b), [Prism](https://huggingface.co/sarvamai/prism), [realtime speech](https://docs.sarvam.ai/api/api-guides-tutorials/speech-to-text/realtime-streaming), [pricing](https://docs.sarvam.ai/api/getting-started/pricing)
- [AI4Bharat](https://huggingface.co/ai4bharat), [Holo-3.1-4B GGUF](https://huggingface.co/mradermacher/Holo-3.1-4B-GGUF)
