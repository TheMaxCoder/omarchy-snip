# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project follows [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.2.1] - 2026-12-07

### Security

- Images saved before 1.2.0 could be hard links to a file in the clipboard history, so a later change to that file changed the saved snippet too. 1.2.0 still previewed, pasted and exported those images, and its notes wrongly said saved images were never hard links. Snip now treats a saved image that is still linked to another file as missing: it isn't previewed, pasted or exported. To keep one, save it again from the Inbox while it's still there, which stores a private copy; otherwise delete it.

## [1.2.0] - 2026-12-06

### Security

- `snip import` only takes images from the export's own `<name>.images/` folder. Records that point anywhere else (absolute paths, `..`, symlinks, hard links, special files) are skipped and listed on stderr, so an import file can no longer pull unrelated local files into your library.
- Snip checks each image's file header before saving, importing, previewing, or pasting it, and takes its type from the file rather than from the label it came with. Files that aren't PNG, JPEG, GIF, WebP, BMP, or TIFF, or are over 64 MiB, are refused.
- Saved images are private copies inside Snip's data folder, never hard links to the original file. (This held only for images saved with 1.2.0 or later; see 1.2.1.) Saved items whose file is outside that folder show as missing and can't be pasted.

### Changed

- `snip export --output backup.json` copies images into `backup.json.images/`, so a backup can be moved and restored on another machine. Re-exporting keeps the image files earlier backups use.
- JSON export to stdout is text-only. `--format json` refuses an output name ending in `.md`.
- Exports from Snip 1.1 and earlier restore text only; re-export from the original library to include images.
- A Markdown directory import skips symlinked and special files.

## [1.1.0] - 2026-11-22

### Added

- Reorder saved snippets within their pinned or unpinned group with `Shift+K` and `Shift+J`.

### Changed

- Pasting, copying, and editing a saved snippet no longer move it.

### Fixed

- Opening Snip or scrolling rows under a still pointer no longer changes the selection.
- Snippet and tab text displays literally instead of interpreting markup.

## [1.0.0] - 2026-11-21

### Added

- Keyboard-first picker for Omarchy 4, with configurable shortcuts and search-first mode.
- Ranked fuzzy search across saved snippets and clipboard history.
- Clipboard, primary selection, and stdin capture; JSON and Markdown import/export.
- `snip doctor` checks for dependencies, config, clipboard history, database integrity, and a shortcut.

### Changed

- Clipboard actions use stable references and Omarchy's file paste helper.
- Saved images survive removal from clipboard history; existing databases migrate in place.
- Editor and terminal selection no longer depend on a specific terminal or editor.
