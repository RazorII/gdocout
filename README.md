# <img src="https://raw.githubusercontent.com/RazorII/gdocout/main/claude-plugin/.claude-plugin/icon.png" alt="gdocout icon" width="40" height="40" align="top"> gdocout

[![release](https://img.shields.io/github/v/release/RazorII/gdocout?sort=semver)](https://github.com/RazorII/gdocout/releases/latest) [![license](https://img.shields.io/github/license/RazorII/gdocout)](LICENSE) [![test](https://github.com/RazorII/gdocout/actions/workflows/test.yml/badge.svg)](https://github.com/RazorII/gdocout/actions/workflows/test.yml) ![platform](https://img.shields.io/badge/platform-macOS%20%7C%20Linux%20%7C%20Windows-black) [![Agent Skills](https://img.shields.io/badge/Agent%20Skills-compatible-0A7CFF)](https://github.com/agentskills/agentskills)

Turn Google Docs, Sheets and Slides into Word, Excel and PowerPoint files **without giving anything your Google password**. Give it one link, the link of a whole shared folder, or a whole Google Drive saved offline, and it saves every file in a format you can open on any computer, offline, for good. Then it tells you which files it couldn't save, and why.

Files shared **"anyone with the link"** come straight from Google, many at a time. Docs, Sheets and Slides that aren't shared that way can come **through your own web browser**, signed in to Google with the account that can open them (`--browser`): gdocout opens each one there, like you clicking Download, and moves the download into the copy. Anything neither route can fetch is reported, never guessed at.

```
gdocout copy ~/Google\ Drive/My\ Drive --dest ~/Drive-offline
gdocout link "https://drive.google.com/drive/folders/…" --dest ~/Downloads
```

## What it does with a Drive folder

On a computer with Google Drive for desktop, a Google Doc isn't really on the disk. It's a 172-byte shortcut file (`.gdoc`, `.gsheet`, `.gslides`) that only holds the file's ID. Copy the folder somewhere else and you've copied the shortcuts, not the documents. gdocout copies the real thing:

- **Ordinary files** (PDFs, photos, Word files…) are copied as they are, and each copy's SHA-256 is checked against the original.
- **Google files** are downloaded from Google in an offline format: Docs → .docx, Sheets → .xlsx (every tab), Slides → .pptx, Drawings → .pdf, My Maps → .kmz. Add a PDF of each (`--pdf also`), save only PDFs (`--pdf only`), or choose others (`--format document=odt,pdf`, `md`, `epub`…).
- **Files it can't save** get a small `.html` link page in their place, saying why, so the copy still shows where they were:
  - **Download turned off**: anyone with the link can view it, but its owner turned off downloading.
  - **Not shared by link**: the file is private or shared only with certain people.
  - **No offline format**: Google Forms and a few other types have no download at all.
- **Shortcuts you added in Google Drive** ("Add shortcut to Drive", often for a folder somebody shared with you) are listed, not followed, when Drive streams your files. To copy a linked folder, run gdocout again with that folder as the source and a new destination.
- **The folder structure is kept** (or `--flat` puts everything in one folder, numbering any names that clash).
- **Nothing is overwritten.** A converted `Report.docx.gdoc` next to a real `Report.docx` becomes `Report (from Google Docs).docx`. If you edited a file in the copy and the original changed too, your version stays and the new one is saved beside it.

Then it writes **`gdocout-report.html`** into the copy: one self-contained page (no internet needed, works on a phone) listing every file, with a folder tree, filters by status, type and extension, search, a CSV download of what you're looking at, and a button that copies the Google links of the files that need their owner's attention.

## What it does with a shared folder's link

If somebody sent you the link of a Google Drive folder that's shared "anyone with the link", gdocout copies it without Google Drive on your computer, a sign-in or a Google API key:

```
gdocout link "FOLDER_LINK" --dest ~/Downloads       # into a folder of its own, named after the shared one
gdocout copy "FOLDER_LINK" --dest ~/Club-papers     # the same, with every option below
```

It looks into every folder inside, converts the Google files, downloads all others as they are, keeps the folder structure and writes the same report. Run the same command again and it continues, or fetches what was added since. Some things are different from a folder on your computer:

- **Nothing is left out silently.** Google has no documented way to list a folder without a sign-in. gdocout reads the page Google makes for showing a folder inside a website. If that page changes so that gdocout can't read all of it, the copy stops with an error.
- **Later edits don't show.** That page has no exact dates, so a second run finds new files, not edited ones. For the newest versions of everything, copy into a new folder. If somebody replaces a file with another of the same name, the new one is saved beside the earlier copy.
- **`--browser` gets Google files only.** An ordinary file that Google refuses, because its owner turned off downloading, is listed with the reason.
- **Ordinary files are checked against the size Google gives**, not against the original's SHA-256, which Google doesn't tell. The report has the SHA-256 of the file you received.
- **Shortcuts in the folder are followed**, if what they lead to is shared by link as well. A file is saved under the shortcut's name, a folder with everything in it. No folder is copied twice, so shortcuts that lead back to where they came from do no harm. One that can't be followed is listed with the reason. `gdocout scan` shows first how much that is, and `--no-shortcuts` only lists them.

## What it does with single links

```
gdocout link LINK [LINK…] --dest ~/Downloads               # Google files, PDFs, photos, whole folders
gdocout link LINK --dest ~/Downloads --name "Club rules"   # under a name of your own
gdocout scan "FOLDER_LINK" --list > links.txt              # the link and path of every file in a shared folder
gdocout link --links-from links.txt --dest ~/Downloads     # the links in a text file, one per line ("-": from a pipe)
```

If a file of the same name is there already, the new one is saved as `NAME (2)`. `--if-exists skip` leaves the old one and doesn't download; for an ordinary file the answer says when size or date show that it isn't the same one. `--if-exists replace` replaces it, except after a link in the same command that failed: the old file may be that one's last copy, so the new one is saved beside it. Two different files of one name in the same command both stay, whatever you choose. A file that comes through your browser is downloaded first and goes by the name the browser gave it.

## Install

```
uv tool install https://github.com/RazorII/gdocout/releases/download/v0.1.6/gdocout-0.1.6-py3-none-any.whl
```

(or `pipx install …`, or `python3 -m pip install --user …`, with the same address). The wheel is attached to the [v0.1.6 release](https://github.com/RazorII/gdocout/releases/tag/v0.1.6), which can't change once it's published; the release page gives its SHA-256. To check that a wheel you downloaded is the one GitHub Actions built from the release's tag, run `gh attestation verify <wheel> --repo RazorII/gdocout`. Python 3.9 or newer, no other dependencies. macOS, Windows and Linux.

There's also a [Claude plugin](claude-plugin/README.md) that runs all of this for you. Install gdocout first: the plugin doesn't install it, and if it's missing, Claude points you back here.

## Use

```
gdocout gui                              # a window in your browser with every option
gdocout scan  FOLDER                     # what a copy would do; writes nothing
gdocout copy  FOLDER --dest NEW_FOLDER   # copy and convert; run it again to continue
                                         # FOLDER is on your computer, or the link of a shared Drive folder
gdocout link  URL [URL…] --dest FOLDER   # just these Google links: files, or whole shared folders
gdocout report NEW_FOLDER                # rebuild the HTML report
```

`gdocout gui` opens a page in your web browser, served by gdocout on your own computer: folder pickers that know where Google Drive keeps its files, every option below as a choice with room for your own, a live progress view, and the equivalent command, so whatever you set up there can also be run from a script. `--source` and `--dest` open it with those folders already chosen.

Options for `copy` (and `scan`, to preview them):

| Option | What it does |
|---|---|
| `--flat` | every file in one folder instead of the original structure (the default keeps it) |
| `--pdf also` / `--pdf only` | a PDF of every Google Doc, Sheet, Slides file and Drawing as well, or instead |
| `--format KIND=FMT[,FMT]` | e.g. `document=docx,pdf`, `spreadsheet=ods`, `presentation=pdf`, `document=md` |
| `--only TYPES` / `--skip TYPES` | e.g. `--only pdf,images,google-docs` or `--skip video,.heic` (types below) |
| `--include PATTERN` / `--exclude PATTERN` | folders or names, e.g. `--include 'Work/'`, `--exclude 'Photos/'`, `--exclude '*.tmp'` |
| `--files-from LIST` | only the paths in a text file, one per line (a folder takes everything in it) |
| `--no-copy` / `--no-convert` | only Google files, or only ordinary files, this run |
| `--limit N` | download only N files from Google this run: a sample, to check they're really shared by link |
| `--recheck` | after an owner changed sharing, ask Google again about the refused files |
| `--browser [NAME]` | for Google files that aren't shared by link: download them through your browser (default, `chrome`, `safari`, `edge`, `firefox`, `brave`, `arc`), signed in to Google as the account Google Drive uses (for a shared folder's link, name it with `--account EMAIL` if the browser has several). Recommended for your own Drive |
| `--downloads DIR` | where that browser saves downloads, if gdocout guesses wrong |
| `--fetch-placeholders` | also ask Google Drive to download ordinary files that are only placeholders (Drive running and signed in) |
| `--no-links` | don't leave link pages for files that couldn't be saved |
| `--no-shortcuts` | in a shared folder's link: only list the shortcuts instead of copying what they lead to |
| `--speed SPEED` | download at most this much a second, all downloads together, e.g. `5MB` or `500KB`. Downloads through your browser aren't slowed |
| `--list` (only `scan`) | print the link and the path of every file the copy would take, one per line; with `--json`, every file with its status |
| `--json` | print the summary as JSON |

Types are categories (`documents`, `spreadsheets`, `presentations`, `pdf`, `images`, `video`, `audio`, `archives`, `text`, `ebooks`, `mapfiles`, `other`), Google types (`google`, `google-docs`, `google-sheets`, `google-slides`, `google-drawings`, `google-maps`, `google-forms`) or extensions (`.heic`). A category includes the matching Google files: `documents` means Word files and Google Docs.

Files left out by a choice are listed in the report as "left out by your choice", and they keep their names: run again without the rule, into the same folder, and they're added. The destination must be empty, or a folder gdocout copied into before (to continue that copy).

## What it needs

- **Python 3.9 or newer.** Nothing else to install, and no administrator rights.
- **Either the files shared "anyone with the link"** (Viewer is enough, downloading allowed), **or your web browser signed in to Google** with an account that can open them, used with `--browser`. Recommended for your own Drive: sign in to the browser with the same account Google Drive uses. Your browser may ask once to allow downloads from docs.google.com. A company or school account may only allow links inside the organisation; the browser route still works for its members.
- **The files really on the disk.** Google Drive for desktop's "stream files" mode keeps placeholders for files you haven't opened. Make the folders available offline in Google Drive first: right-click the folder › Offline access › Available offline, and wait for the green ticks, or switch Drive to "Mirror files" (Settings › Preferences › Folders from Drive). Only you can change that setting. `--fetch-placeholders` makes gdocout ask Drive for the stragglers itself. Google Docs, Sheets and Slides are only tiny shortcut files in Drive. A copy asks Drive for those by itself, then downloads the documents from Google.
- **Permission to read the folder.** On macOS, the app you run gdocout from (Terminal, Claude…) needs access to Google Drive's folder, granted in System Settings › Privacy & Security › Files and Folders (or Full Disk Access). gdocout says so plainly when that's what's in the way.
- **Room for the copy** and permission to write to the destination; `gdocout scan` tells you how much it will copy.
- **Internet access to Google**: `docs.google.com`, `*.googleusercontent.com` (where the downloads come from), `www.google.com` for My Maps, and `drive.google.com` and `drive.usercontent.google.com` for links to folders and ordinary files.

- **Behind a proxy**, nothing special: gdocout uses the one your system is set to, or the one in the `HTTPS_PROXY` environment variable.

gdocout never handles a Google password, API key or browser cookie.

## Where it runs

- **On its own**, from a terminal or `gdocout gui`, on macOS, Windows or Linux.
- **Claude Code** with the plugin: everything.
- **Claude Cowork**: not tested, and gdocout isn't made for it. Cowork runs its commands in a separate environment, for most tasks on Anthropic's servers. gdocout isn't installed there, and your Drive folder can be reached only through Claude Desktop. Use Claude Code or `gdocout gui` instead.

## How fast, and Google's limits

Google publishes no limit for these download links, so gdocout finds a safe pace as it goes. It starts with 2 downloads at once and adds one after every 12 clean answers, up to 8. Any sign of throttling (HTTP 429, Google's "unusual traffic" page) halves that and pauses: 30 seconds, doubling each time, up to 15 minutes. After about half an hour of refusals it stops. Everything finished so far is saved, and running the same command later continues where it left off.

Measured on a home connection (October 2026): about 1.8 s per Doc or Sheet, 4 s for a 3 MB deck; 200 Google files in 86 s, about 140 a minute including the slow start, and up to about 220 a minute at 8 at once. A few hundred files take minutes; thousands take tens of minutes. A 17 MB Word export downloaded fine (the 10 MB limit you may read about is the Drive API's, which gdocout doesn't use). There's no benchmark page: Google converts the files on its own servers, so a benchmark would measure Google, not gdocout.

## How it knows a file is good

Google answers many errors with a web page, often with "200 OK", so a download that "worked" proves nothing. Before a file counts:

1. It isn't empty and isn't a web page.
2. Its first bytes match the format (ZIP for Office files, `%PDF-` for PDF…).
3. For Office files: every part inside passes its checksum, the parts Word, Excel or PowerPoint need are there, and the main XML parses.
4. Facts are read out of it for the report: words and pictures in a document, sheet names, slide count, PDF pages. A valid but empty-looking file gets a warning.

Files are written under a temporary name and only renamed into place after they pass, so nothing half-written ever carries a file's real name. When the download of a big ordinary file breaks off, what came so far stays as `NAME.gdocout-partial`, and gdocout goes on from there, in the same run or the next one. It does so only if Google still gives the file the same date, and starts afresh otherwise. (When the disk is full, the part is removed to make room.) (Google makes the Word, Excel and PowerPoint files anew for each download, so those always start from the beginning.)

## What Google's answers mean

| Download link | View page | gdocout says |
|---|---|---|
| 200 and a valid file | – | converted |
| 401 | 200 | download turned off by the owner |
| 401 | 401 | not shared by link |
| 404 | – | not found (deleted, or a wrong shortcut) |
| 403 | – | failed, retried next run (can be a temporary limit on a busy file) |
| 429 / "unusual traffic" | – | slow down and try again |

Older files shared by link before Google's 2021 security update carry a *resource key* in their shortcut file; gdocout sends it along, both in the link and in the header Google documents for it.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | finished: everything that could be saved was saved |
| 1 | finished, but some files or extra formats failed, or Google Drive didn't deliver some that `copy` asked it for (the next run tries them again); or a `link` wasn't converted |
| 2 | a problem with the request: paths, permissions, a destination in use for another folder, an unknown type or format |
| 5 | Google kept refusing downloads from this connection, so the copy stopped with everything so far saved; run the same command later, an hour or more, to continue |
| 130 | stopped by hand; the same command continues |

## What's planned

Nothing here has a date yet.

- Following your Google Drive shortcuts in a folder on your computer, too, as it does in a shared folder's link.
- A tested answer for Claude Cowork. Nobody has tried gdocout in it yet.

Smaller things you can run into today are in SUPPORT.md's [Known and planned](SUPPORT.md#known-and-planned).

## Questions, bugs and changes

Ask questions in [Discussions](https://github.com/RazorII/gdocout/discussions/categories/q-a). Report bugs in [Issues](https://github.com/RazorII/gdocout/issues). To fix something yourself, see [CONTRIBUTING.md](CONTRIBUTING.md).

## Privacy

gdocout talks only to Google, sends only the IDs of the files it downloads, keeps no cookies and needs no account. See [PRIVACY.md](PRIVACY.md).

## License

MIT. Made by RazorII.
