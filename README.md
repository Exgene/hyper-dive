# hyper-dive

Talk to your computer in your own language and watch it do the work.

hyper-dive is a real-time desktop agent for Linux (Hyprland). Press a key, speak
or type in Hindi, Kannada, Hinglish, English and more, and it operates your apps.
It is inspired by OpenAI Skydive and uses Sarvam models by default.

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
