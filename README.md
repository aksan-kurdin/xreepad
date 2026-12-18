# XreePad

XreePad is a local-first desktop notes app with a hierarchical notebook tree and Markdown notes.

Copyright © Aksan. XreePad is licensed under the GNU General Public License
version 3 only; see [LICENSE](./LICENSE).

The current first slice includes:

- Multiple notebooks, each stored in its own folder with a SQLite database and `attachments` directory.
- Reopens the last used notebook with the last active note selected.
- Nested notes, title editing, note deletion, and autosave.
- Create a note from clipboard text with **Notes > New Note from Clipboard** or Ctrl+Shift+V; the first non-empty line becomes the title.
- English File, Edit, Notes, Format, Insert, and View menus for notebook and editor actions.
- A main toolbar for notebook, note, and editor formatting actions, with English tooltips.
- A WYSIWYG editor with an **Edit Markdown** mode.
- Checklist formatting from the Format menu or toolbar, with clickable Visual checkboxes saved as standard Markdown task-list items (`- [ ]` and `- [x]`).
- GFM pipe tables with an insert-table dialog, editable visual cells, keyboard
  cell navigation, draggable/numeric column sizing, and context-menu column
  insertion. Visual column widths are saved per note as XreePad metadata and
  are not added to exported Markdown.
- Editor undo/redo with toolbar buttons, Ctrl+Z/Ctrl+Y shortcuts, and up to 100 history states per note retained across note and editor-mode switches while the notebook is open.
- Pasting multiline or long text into a blank "New note" can set its title from the first non-empty line while keeping the pasted body unchanged.
- Keyboard navigation: Tab from the tree or title and Enter from the title open the active editor; Ctrl+Tab switches between the tree and editor; F2 from the editor focuses and selects the title; Tab/Shift+Tab insert/remove literal tab indentation.
- Visual table navigation: Up/Down moves between rows; Left/Right moves between cells at the start/end of cell text; Tab/Shift+Tab moves across cells, with Tab adding a row at the end.
- Note view zoom can be reset to 100% with Ctrl+0, from the View menu, or toolbar. Attached images have a visible frame and resize handle; resizing preserves aspect ratio and is saved per note.
- Tree shortcuts: Insert adds a child; Enter adds a sibling below; Shift+Enter adds a sibling above; Ctrl+Up/Down moves a node; Ctrl+Left/Right outdents/indents it.
- Tree drag-and-drop: drop onto a note to make it a child; drop above or below a note to insert it as a sibling; drop on empty tree space to move it to the end of the root level.
- Notebook search with Ctrl+F: case-insensitive matches in note titles and Markdown content, with snippets and direct navigation to each result.
- File attachments copied into the active notebook; supported previews have **Open with system app**, **Generate summary** (where supported), and **Hide** controls. Hide collapses the preview to a clip icon that opens the file, a blue filename label, and an eye icon that restores the inline preview; this state is saved per attachment in the note. Attachment titles are blue text, not links. Images recognized as `image/*` are inserted inline by default, constrained to the note width, and can be resized. Audio files (`.aac`, `.flac`, `.m4a`, `.mp3`, `.oga`, `.ogg`, `.opus`, `.wav`, `.wma`) get inline playback controls; playback depends on Qt WebEngine codec support. Other files default to links marked with a clip icon. Double-click the clip icon in the attachment panel to open an attachment with the default system app. Unreferenced attachments are cleaned after saves when the notebook closes or is switched.
- Notebook export and restore as a portable ZIP archive. Replaced data is kept in a backup folder.
- PDF attachments render as a scrollable multi-page preview inside the note; TXT, CSV, and Markdown attachments get inline previews, each with a button to open the system app. Text/Markdown previews are limited to 50,000 characters and CSV previews to 100 rows.
- Attachment text extraction for PDF, TXT, Markdown, and CSV, preserving page or line/row references. Scanned PDFs use local Tesseract OCR when installed; audio/video attachments can be transcribed locally with the optional faster-whisper extra and cite timestamps.
- Local keyword retrieval splits extracted text into bounded overlapping context chunks and keeps the originating page or line/row references. Retrieval is lexical, not semantic.
- Attachment summaries and Q&A across one or all supported attachments in the active note use an Ollama adapter restricted to loopback URLs. Inline video cards include **Generate summary** and an **Ask** box; the video audio is transcribed locally before the AI task. Configure the Ollama model, Whisper model size and speech language, and Tesseract OCR language in **Edit > Preferences**. Speech language defaults to auto-detect; OCR options are populated from installed Tesseract languages. Ollama and a model must be installed separately; for a first model, run `ollama pull qwen3:4b`, then choose it in Preferences. Summaries are read-only, saved with the note, and regenerated in place. Q&A results are temporary and disappear when you switch notes or close the notebook. Cross-attachment answers cite the filename and page, line/row, or timestamp; if some files cannot be read, the answer includes a warning and uses the readable files.
- Attachment AI progress distinguishes extraction/transcription from Ollama generation and reports both durations. Ollama keeps the selected model loaded for 10 minutes after each request.
- Install media transcription with `python -m pip install -e ".[transcription]"`. The selected Whisper model is downloaded once for local use; attachment content is not uploaded. Install Tesseract separately for OCR and ensure it is on `PATH`. Tesseract language selection can be configured in **Edit > Preferences**; `XREEPAD_OCR_LANGUAGE` remains the default when no preference has been saved.
- Video attachments play in an inline Qt overlay with visible play/pause, seeking, volume, and a system-app fallback.
- Drag files from Explorer into the active note to attach them at the pointer's caret position; the caret indicator follows the pointer while dragging.
- A resizable panel below the note shows attachments from the active note only, each with a clip icon; minimize or restore the panel, and double-click an item to open it with the system app.
- XreePad app icon for the Windows window/taskbar and shortcuts. Help > About
  shows the app version, Copyright © Aksan, GPL v3 warranty notice, bundled
  license text, direct dependency license references, and source repository.

Undo/redo history is reset when the app closes or switches notebooks.
The File menu has a Save Note command (Ctrl+S) and keeps up to 10 recently opened notebooks for quick access.

## Run from source

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e .
xreepad
```

The app opens a starter notebook under the current user's application data folder. Each notebook is a folder containing `notes.db` and an `attachments` folder.

## Tests

```powershell
python -m unittest discover -s tests
```

Notebook archives contain the SQLite database and attachments so a notebook can be moved to another PC. Restore validates the archive and keeps replaced notebook data in a backup folder.

## License

This project is licensed under the **GPLv3 License**.

See the LICENSE file for more details.
