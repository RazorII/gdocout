# Support

Questions go to [Discussions](https://github.com/RazorII/gdocout/discussions/categories/q-a), bugs to [Issues](https://github.com/RazorII/gdocout/issues), security problems to [SECURITY.md](SECURITY.md).

## What never goes in an issue

An issue is public. Leave out Google links and file IDs (anyone with the link can open a file that's shared that way), file and folder names, email addresses, the report, and anything from the copy's `.gdocout` folder. Say what kind of file it was, what gdocout answered, and your system, Python and gdocout versions.

## Known and planned

- **A folder somebody shared with you can be missing from the copy.** If you added it to your Drive as a shortcut and Google Drive streams your files, your computer only has a link to it, and gdocout doesn't follow links. The report lists it as "Shortcut, not followed". To copy it, run gdocout again with that folder as the source and a new destination. If you don't need it, `--exclude` takes it off the list. If Google Drive mirrors your files, shortcuts to single files are copied like any other file; shortcuts to folders aren't. (In a shared folder's link, gdocout follows shortcuts.)
- **A shortcut in a shared folder is listed as "not followed".** What it leads to isn't shared "anyone with the link" itself, was deleted, or is something without a file, such as a Google Site. The report says which. "The same folder as …" means that its files are in the copy already, at that place.
- **A file ending in `.gdocout-partial`** is the first part of a big download that broke off. Run the same command again and gdocout goes on from there. If you don't want the file any more, delete the part.
- **An edit you made online can be missed when you run the same copy again.** gdocout fetches a Google file again only if its shortcut file on your computer changed. In tests on a Mac, with streamed and with mirrored files, Google Drive updated that file within seconds of every edit, but only while it was running. Google doesn't promise this, and it hasn't been tested on Windows. If an edit is missing, delete the file from the copy and run the same command again, or copy into a new folder.
- **A shared folder's link: files edited since the last run aren't fetched again.** Google's list of a shared folder has no exact dates, so gdocout sees only that a file is new or gone. To get the newest version, delete the file from the copy and run the same command again, or copy into a new folder.
- **"Google's page of this folder isn't what gdocout expects."** gdocout reads a page Google can change at any time. It stops instead of copying part of the folder. Check for a newer gdocout, or look in the Issues whether it's known.
- **Files put into a shared folder a few minutes ago may be missing.** Google's list can need a while to catch up, longer for thousands of files, and doesn't say so. Run the same command again later to fetch them. Folders with 5,000 files were listed in full (December 2026).
- **A folder that isn't shared "anyone with the link" can't be opened by its link**, also not with `--browser`: gdocout has no way to see what's in it. Copy it from Google Drive for desktop instead.
- **Your browser saves downloads somewhere else.** gdocout finds the folder by itself for Chrome, Edge and Brave, also when one of them is your default browser and you don't name it. For any other browser it expects your system's own downloads folder. If you changed it there, pass `--downloads FOLDER`.
- **A Google file you edited in the copy can get a second one beside it although nothing changed online.** This happens when the date of its shortcut file moves, for example after a comment. Google's downloads differ every time, so gdocout can't tell that nothing changed. Your version stays; delete the one you don't need.
- **On Linux and in private windows, a document renamed in Google a moment ago may not be picked up through the browser**, because gdocout can go only by its name there. It says which file it left in your downloads folder. Meanwhile, give the document's shortcut file (`.gdoc`, `.gsheet` or `.gslides`) the new name and run the same command again.
- **The browser route is slow**, about ten files a minute, one at a time. Files shared by link don't need it.
- **Claude Cowork hasn't been tested**, and gdocout isn't made for it. See [Where it runs](README.md#where-it-runs).
