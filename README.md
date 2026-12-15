# XreePad

XreePad is a local-first desktop notes app with a hierarchical notebook tree and Markdown notes.

The current first slice includes:

- Multiple notebooks, each stored in its own folder with a SQLite database and `attachments` directory.
- Nested notes, title editing, note deletion, and autosave.
- English File, Edit, Notes, Format, Insert, and View menus for notebook and editor actions.
- An icon-only main toolbar for notebook and note operations, with English tooltips.
- A WYSIWYG editor with Markdown toolbar actions and an **Edit Markdown** mode.
- GFM pipe tables with an insert-table dialog, editable visual cells, keyboard
  cell navigation, draggable/numeric column sizing, and context-menu column
  insertion. Visual column widths are saved per note as XreePad metadata and
  are not added to exported Markdown.
- Editor undo/redo with toolbar buttons, Ctrl+Z/Ctrl+Y shortcuts, and up to 100 history states per note retained across note and editor-mode switches while the notebook is open.
- Pasting multiline or long text into a blank "New note" can set its title from the first non-empty line while keeping the pasted body unchanged.
- Keyboard navigation: Tab from the tree or title opens the active editor; Ctrl+Tab switches between the tree and editor; F2 from the editor focuses and selects the title; Tab/Shift+Tab insert/remove literal tab indentation.
- Visual table navigation: Up/Down moves between rows; Left/Right moves between cells at the start/end of cell text; Tab/Shift+Tab moves across cells, with Tab adding a row at the end.
- Tree shortcuts: Insert adds a child; Enter adds a sibling below; Shift+Enter adds a sibling above; Ctrl+Up/Down moves a node; Ctrl+Left/Right outdents/indents it.
- Tree drag-and-drop: drop onto a note to make it a child; drop above or below a note to insert it as a sibling; drop on empty tree space to move it to the end of the root level.
- Notebook search with Ctrl+F: case-insensitive matches in note titles and Markdown content, with snippets and direct navigation to each result.
- File attachments copied into the active notebook; images are inserted inline and other files become links marked with a clip icon. Double-click the clip icon to open an attachment with the default system app. Unreferenced attachments are cleaned after saves when the notebook closes or is switched.
- Notebook export and restore as a portable ZIP archive. Replaced data is kept in a backup folder.
- PDF attachments render as a scrollable multi-page preview inside the note; TXT, CSV, and Markdown attachments get inline previews, each with a button to open the system app. Text/Markdown previews are limited to 50,000 characters and CSV previews to 100 rows.
- Video attachments play in an inline Qt overlay with visible play/pause, seeking, volume, and a system-app fallback.
- Drag files from Explorer into the active note to attach them at the pointer's caret position.
- A panel below the note shows attachments from the active note only, each with a clip icon; double-click an item to open it with the system app.
- XreePad app icon for the Windows window/taskbar and shortcuts, with the logo in Help > About.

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
