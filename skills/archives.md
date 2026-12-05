---
name: archives
description: Inspect, edit and repack .zip, .rar and .7z files.
triggers: zip, rar, 7z, archive, extract, unpack, repack, compress
---
# Working with archives

1. `list_archive` before extracting.
2. `extract_archive` into a new empty folder, for example `work/<name>`.
3. Edit the extracted files like any project files. Do not run programs from an unfamiliar
   archive without telling the user what you are about to run.
4. `create_archive` into a NEW file name; keep the original untouched.
5. `.rar` creation needs WinRAR. If it is unavailable, produce `.zip` or `.7z` and say so.
