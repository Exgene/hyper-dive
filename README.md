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

## License

[MIT](LICENSE)
