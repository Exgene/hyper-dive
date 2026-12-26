# What a person can do in YouTube Music

Explored in the desktop app 3.11 (`com.github.th_ch.youtube_music`), signed out, India, December 2026.
The page is served by YouTube and changes without notice: two different player bars appeared within one hour.

- **Works** - works signed out, so it can be tested here
- **Account** - needs a signed-in account, so it is untestable here
- **Seen** - the control is there, but nobody has pressed it in the lab yet
- **Not offered** - the app has no such thing

The last column names the scenario in `music_scenarios.py` that covers it.

## Playback

| What | How | State | Scenario |
|---|---|---|---|
| Resume a paused song | Play button, `space`, `;`, media player interface | Works | `resume`, `kannada_resume` |
| Pause | Pause button, `space`, `;`, media player interface | Works | `pause`, `hindi_pause`, `pause_elsewhere` |
| Next, previous | Buttons, `shift+n`, `shift+p`, media player interface | Works | `next`, `previous`, `hinglish_next` |
| Skip or go back 10 s | `l`, `h`, or setting the position | Works | `seek_forward`, `seek_back_vague`, `hinglish_seek` |
| Jump to a time | "Seek slider", or setting the position | Works | `jump` |
| Restart the song | Position 0, or Previous once | Works | `restart`, `play_again` |
| Volume | Slider in the bar. It is invisible until the pointer is over the speaker button, and a click on its place then opens or closes the player page. The media player interface accepts a volume and ignores it, so hyper-dive changes the app's own sound stream, which is why the lab needs a sound server | Works | `volume` |
| Mute, unmute | Button that changes its name, `m`. Not visible in the media player interface | Works | `mute`, `unmute` |
| Shuffle | Button in the bar, `s`. Not in the media player interface, and the button does not tell its state: only the order of the queue changes. Does nothing behind a single song, where there are only suggestions | Works | `shuffle` |
| Repeat off, all, one | One button that cycles and names its state, `r`. Not in the media player interface | Works | `repeat_one`, `repeat_off` |
| Playback speed | A plugin, off by default | Seen | |

## Search

| What | How | State | Scenario |
|---|---|---|---|
| Search | Box at the top, Enter | Works | `only_search` |
| Suggestions while typing | List under the box: words, then songs that can be played directly | Works | |
| Songs, videos, albums, artists, playlists, podcasts, episodes, profiles | Tabs above the results. Their order changes from search to search, and once more about a second after the results appear | Works | `albums_filter` |
| Clear the filter | "Clear filters" | Works | |
| Misspelled words | Corrected by the site | Works | `misspelled` |
| Hindi and Kannada script | Typed as it is | Works | `hindi_song`, `kannada_song` |
| Play a result | "Play ..." button on its cover | Works | `play_named`, `play_by_artist`, `search_then_first` |

## Queue

| What | How | State | Scenario |
|---|---|---|---|
| See it | Player page, "UP NEXT" | Works | `show_queue` |
| Play next | Right click on a song, "Play next". Starts at once if the queue is empty | Works | `play_next` |
| Add to the end | Right click on a song, "Add to queue" | Works | `add_queue` |
| Remove a song | Right click on a song in the queue, "Remove from queue" | Works | |
| Clear | No single button was found; playing something else replaces it | Not offered | |
| Auto-play similar songs | Switch in the queue, on by default | Seen | |
| Change the mood of the mix | "Popular", "Discover", "Deep cuts" and others above the queue. They depend on the song | Seen | |
| Save the queue as a playlist | "Save" | Account | |

The menu button of a row exists only while the pointer is over the row. Right click always works.

## Finding music

| What | How | State | Scenario |
|---|---|---|---|
| Home sections | "Song mixes", "India's biggest hits", seasonal ones. They change on every start | Works | `home_section` |
| "Listen again", most played, personal "Quick picks" | Home. Built from the listening history | Account | |
| Moods | "Romance", "Relax", "Party" and others on top of home | Works | `relaxing` |
| Explore, charts | Explore, Charts, with a choice of country | Works | `charts`, `charts_playlist` |
| New releases | Explore, "New releases" | Works | `new_releases` |
| Artist page | Result or link: top songs, shuffle, mix | Works | `artist_page` |
| Album page | "Go to album" in a song's menu, or the album link in a list of songs | Works | `album`, `song_album` |
| Moods and genres | Explore, "Moods and genres" | Seen | |
| Radio, mix | "Start mix" in a song's menu, "Mix" on an artist page | Works | |

## The current song

| What | How | State | Scenario |
|---|---|---|---|
| Lyrics | Player page, "LYRICS". The text is one static element | Works | `lyrics` |
| Comments, related | Tabs on the player page | Seen | |
| Credits | "View song credits" in the menu | Seen | |
| Song or video | Offered only for some songs; not seen in the lab | Seen | |
| Miniplayer, full screen | Buttons on the picture | Seen | |
| Share | "Share" in the menu: a link to copy, or other sites | Works | |
| Like, dislike | Buttons in the bar | Account | `like` checks that it is not claimed |
| Download | "Download Premium" in the menu | Account | |

## Library

| What | State |
|---|---|
| Library, liked songs | Account |
| Create, open and edit playlists, save to a playlist | Account |
| History (clock at the top; its button has no name) | Account |
| Subscribe to an artist | Account |

## Settings and plugins

| What | How | State |
|---|---|---|
| Site settings | Three dots at the top; the button has no name, only its parent is called "Settings" | Seen |
| Plugins (about 40, such as Equalizer, Crossfade, Downloader) | "Plugins" in the menu bar. The open menu is not in the active window's list of controls | Seen |
| App options | "Options", "View", "Navigation" in the menu bar, same limitation | Seen |

## Windows

| What | State | Scenario |
|---|---|---|
| Go to the app when it is open on another workspace | Works | `switch_to_app` |
| Control it from another workspace without going there | Works | `pause_elsewhere` |
| Open it when it is closed | Works | `open_closed` |
