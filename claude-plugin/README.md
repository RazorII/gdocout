# gdocout plugin for Claude

Turns Google Docs, Sheets and Slides into Word, Excel and PowerPoint files without signing in to Google, for files shared "anyone with the link". Give Claude one link, the link of a whole shared folder, or point it at a whole Google Drive saved offline: it copies everything, converts every Google file it can, and tells you which ones it couldn't save and why (download turned off by the owner, not shared by link, deleted, or a type like Google Forms that has no download). A self-contained HTML report lists every file, with filters and a folder tree.

## Requirements

- gdocout 0.1.6 or newer, installed as [its README says](https://github.com/RazorII/gdocout#install). The plugin doesn't install it. It needs Python 3.9 or newer and nothing else.
- A place where Claude can run commands: Claude Code on macOS, Windows or Linux.
- Internet access to Google.
- For files that aren't shared "anyone with the link": your web browser signed in to Google with an account that can open them (recommended: the account Google Drive uses).

## What the plugin runs and connects to

- **The plugin is one skill**: instructions that tell Claude how to use the `gdocout` command. It has no hooks, no MCP servers and no background processes.
- **It runs one command, `gdocout`**: Python, standard library only, MIT licensed, source at [github.com/RazorII/gdocout](https://github.com/RazorII/gdocout). The plugin doesn't install it: if it's missing or too old, Claude tells you and points you to the install instructions in gdocout's README.
- **It connects to these sites and no others:**
  - `docs.google.com`: Google's own download links for Docs, Sheets, Slides and Drawings, and, when Google refuses one, that file's view page once, to tell "download turned off" from "not shared".
  - `*.googleusercontent.com`: where Google serves those downloads from (it redirects there).
  - `www.google.com/maps`: the download link for Google My Maps.
  - `drive.google.com` and `drive.usercontent.google.com`: for the link of a shared folder or an ordinary file, the list of what's in the folder, where the shortcuts in it lead, and the files themselves.
  No telemetry, no analytics, no other servers ([privacy policy](https://github.com/RazorII/gdocout/blob/main/PRIVACY.md)).
- **It never handles a Google password, token or cookie.** Files shared "anyone with the link" are fetched without signing in. For the rest, with the user's OK, gdocout opens Google's download link in the user's own web browser (`--browser`), which downloads it with the user's own sign-in; gdocout then moves the finished file from the browser's download folder into the copy.
- **With `--browser`, it looks at a few more things.** To know which download is the right one, it reads the address the browser noted on new files in the downloads folder, and their names. If no browser is named, it asks the system which one is the default (`osascript` on a Mac, `xdg-settings` on Linux, a system call on Windows) and where the downloads folder is. With Chrome, Edge or Brave, named or as the default, it also reads two of that browser's settings files, `Local State` and `Preferences`, and uses only the profile's name and the download folder from them. It never opens the files that hold cookies, history or passwords.
- **It reads the folder the user names and writes only into the destination the user names.** Claude asks for the destination every time.
- **The window** is a page gdocout serves to the user's own browser at `127.0.0.1` (this computer only, with a random secret in the address). Its folder buttons open the system's own folder dialog, through `osascript`, PowerShell, `zenity` or `kdialog`.
- When Google Drive for desktop keeps Google's shortcut files (`.gdoc` and so on) only as placeholders, a copy reads them, so that Drive downloads them. With `--fetch-placeholders`, it does the same for ordinary files. A second Python process does each read, with a time limit.

## Examples

- "Save this Google Doc as a Word file: https://docs.google.com/document/d/…" Claude downloads it as .docx and checks it.
- "Save everything in this shared Drive folder: https://drive.google.com/drive/folders/…" Claude asks where to put it, shows what's in it, and copies it with its folders.
- "My friend's whole Google Drive is in this folder. Make a copy I can open without Google." Claude asks where to put it, looks through the folder, tries a sample to check the files really are shared by link, copies everything, then summarises what needs the owner's attention and opens the report.
- "Copy only the Google Docs and the PDFs, and give me a PDF of each Doc too." Claude sets the choices, shows what that would include, then copies.
- "Here's a list of Google links. Save them all, but skip what I have already." Claude passes the list on and tells you what was new.
- "I'd rather pick the options myself." Claude opens gdocout's own window in your browser, with every option and a Start button. It works without Claude too.
- "These are all my own files, and I'm signed in to Google in Safari." Claude adds the browser route, so files that aren't shared by link come through your own browser too.
- "Which of these Google files can't be downloaded?" Claude runs a copy and lists them by reason.
- "The owner re-shared some files. Try those again." Claude asks Google again about only the refused files.

## Install

In a Claude Code chat:

```
/plugin marketplace add RazorII/claude-plugins
/plugin install gdocout@razorii
```

Or in a terminal:

```
claude plugin marketplace add RazorII/claude-plugins
claude plugin install gdocout@razorii
```

## Permissions

Claude Code asks before each new command it runs. So that a copy doesn't stop on a permission request, allow the four commands the skill runs on its own, in both forms it uses, in your Claude Code permission settings (`permissions.allow` in `~/.claude/settings.json`). The second form is how Claude runs gdocout while `~/.local/bin` isn't on your shell's PATH, as it often isn't right after the first install:

```json
{
  "permissions": {
    "allow": [
      "Bash(gdocout --version:*)",
      "Bash(gdocout scan:*)",
      "Bash(gdocout link:*)",
      "Bash(gdocout copy:*)",
      "Bash(~/.local/bin/gdocout --version:*)",
      "Bash(~/.local/bin/gdocout scan:*)",
      "Bash(~/.local/bin/gdocout link:*)",
      "Bash(~/.local/bin/gdocout copy:*)"
    ]
  }
}
```

`gdocout scan` only reads the folder you name, or asks Google what's in it if you gave a link. `gdocout link` and `gdocout copy` write only into the destination you name, which Claude asks you for every time. Every other command stays on ask: Claude Code shows its permission prompt before Claude opens gdocout's window in your browser (`gdocout gui`).

Source, issues and the full documentation: [github.com/RazorII/gdocout](https://github.com/RazorII/gdocout). MIT licensed.
