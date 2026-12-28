# hyper-dive

Talk to your computer in your own language and watch it do the work.

hyper-dive is a real-time desktop agent for Linux (Hyprland). Press a key, speak
or type in Hindi, Kannada, Hinglish, English and more, and it operates your apps.
It is inspired by OpenAI Skydive and uses Sarvam models by default.

[Watch it work](https://exgene.github.io/hyper-dive/): 15 seconds, one uncut take.

Early development. See [docs/RESEARCH.md](docs/RESEARCH.md) for the design.

## Skills

When something does not go well in one app or on one website, write down how to do it there. Put a
Markdown file into `~/.config/hyper-dive/skills/`:

```markdown
---
name: YouTube Music
apps: youtube_music            # window classes, see `hyprctl clients`
sites: music.youtube.com       # with everything below it
words: yt music                # also read when a request has one of these
---
- Charts: click "Explore" at the side, then "Charts".
```

It is read only for that app, site or name, and again as soon as you save it. Up to 4000 characters are
used. A file with the same name as one in `hyperdive/skills/` replaces it. A skill gives advice, not
permission: every action is still checked. Read skills from other people before you use them.

### Teach it a website

Give it the address: "learn how to use en.wikipedia.org". Or open the site and say "learn how this website works". It
tries a few everyday things there, writes down how they are done, and tries them again with its notes, which takes some
minutes. It keeps them only if they went at least as well. While it learns it only looks around: it does not sign in, send,
buy or change anything, and fills in nothing but search fields.

What it learned is in `~/.config/hyper-dive/skills/learned/`, one Markdown file for each site. After your requests on such
a site, once the conversation is over, it corrects the file if it had to take a detour. The version before is kept beside it
as `.previous`, and comes back if requests then go wrong. What you typed is left out. Notes that name a person, or make sense
only for that one request, are sorted out by a model, so read the file now and then.

A file that you change is yours, and is never overwritten. Delete it to have the site learned anew. To turn off the
automatic corrections, add this to `~/.config/hyper-dive/config.toml`:

```toml
improve_skills = false
```

## Your own apps

"Open my terminal", or browser, file manager, text editor, mail, music player, video player, image viewer or PDF viewer,
opens the one you use. hyper-dive takes the first of these that names an installed app of that kind:

1. a key in your Hyprland config that starts one, in Lua or the older format, with everything it loads
2. a program that Hyprland starts at login
3. `TERMINAL`, `BROWSER`, `VISUAL` or `EDITOR`, set in that config or in the environment
4. the default apps of your desktop (`mimeapps.list`, `xdg-terminals.list`)

A change counts at once. The files are only read, never run or changed. An app without a window of its own, such as Neovim,
opens in your terminal. If you name an app, that one opens. To use another terminal, add `terminal = "kitty"` to
`~/.config/hyper-dive/config.toml`.

## Files in a terminal

"Open the readme", "go to line 5" or "replace red with yellow and save it" work in the Neovim or Vim that is in front, with your own
keys, plugins included. "Here" and "the current directory" are where the program in front is: the editor, the tmux pane or the shell.
What an editor shows is read only if you ask about it, and never from files that only you may read or that git ignores.
A command that needs a terminal of its own gets a new tmux tab in the same directory, or a new window if you do not use tmux.

## Your own shortcuts

Many people change the keys of their programs, and then the usual ones do something else. hyper-dive looks up yours in the
program in front, each time, so a change counts at once. It knows where to look for Neovim, Vim, tmux, Ghostty, kitty, Zed, and VS Code
and the editors made from it. In a terminal it asks before it presses one, and says what the key does.

Another program takes no code if its keys are listed one to a line, in a file or by a command. Describe it in
`~/.config/hyper-dive/shortcuts.toml`:

```toml
["My editor"]
runs = "myedit"                            # a program in a terminal; or window = "...", the class of its windows
file = "~/.config/myedit/keys.conf"        # or command = ["myedit", "--list-keys"]
line = '^map (?P<keys>\S+) (?P<does>.+)$'  # a regular expression
```

`between`, `prefix` and `all` are explained in `hyperdive/shortcuts.py`, where a source with code of its own is one function.

## Pictures of windows

Off unless you turn it on. Some apps do not tell what is on their screen, or their buttons do nothing; what they show is
then out of reach. To let hyper-dive look at them, add this to `~/.config/hyper-dive/config.toml`:

```toml
pictures = true
```

It then takes a picture of that one window and sends it to the vision model (Sarvam, unless you chose another), asks a
second model before each click whether that is the right button, and checks the action like any other. It never takes one
of a terminal or a password manager.

## Remembering you

Off by default. With `remember_me = true` in `~/.config/hyper-dive/config.toml` and `uv sync --extra memory`,
hyper-dive learns lasting facts from what you ask ("Beast Mode is my gym playlist") and uses them later, in any
language. [Mem0](https://github.com/mem0ai/mem0) keeps them on your computer, in
`~/.local/share/hyper-dive/facts`; delete that folder and they are gone. Your requests go to the models you chose,
as they do anyway. Requests with long numbers or words such as "password" are never learned from, and neither is
anything on the screen. It takes about 100 MB of memory while it is on.

## What it asks before doing

`approve` in `~/.config/hyper-dive/config.toml` decides:

- `"ask"` (the default): before anything risky.
- `"auto"`: only before what deletes, pays, cannot be judged or looks unsafe.
- `"never"`: before nothing at all. It deletes, pays, sends and runs commands at once, and a web page that tricks it can make it do
  so too. What does not serve your request, what may already have been done, and what cannot be checked is left out instead of asked about. Esc twice, the
  mouse and your voice still stop it. Only use it where a mistake is no disaster.

## When something goes wrong

With `keep_log = true` in `~/.config/hyper-dive/config.toml`, every request is written down together with what was planned, done
and seen. `uv run python -m hyperdive log` prints the last ones, and `log --repeats` only those in which something was done more
than once. It is off by default, stays on this computer in `~/.local/state/hyper-dive/log`, and is deleted after about a week.
It holds what you asked for, what was typed for you and texts from the screen, so look through it before you share it.

## License

[MIT](LICENSE)
