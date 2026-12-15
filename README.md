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
- Editor undo/redo with toolbar buttons, Ctrl+Z/Ctrl+Y shortcuts, and a session history that works across Visual/Markdown mode switches.
- Pasting multiline or long text into a blank "New note" can set its title from the first non-empty line while keeping the pasted body unchanged.
- Keyboard navigation: Tab from the tree or title opens the active editor; Ctrl+Tab switches between the tree and editor; F2 from the editor focuses and selects the title; Tab/Shift+Tab insert/remove literal tab indentation.
- Visual table navigation: Up/Down moves between rows; Left/Right moves between cells at the start/end of cell text; Tab/Shift+Tab moves across cells, with Tab adding a row at the end.
- Tree shortcuts: Insert adds a child; Enter adds a sibling below; Shift+Enter adds a sibling above; Ctrl+Up/Down moves a node; Ctrl+Left/Right outdents/indents it.
- File attachments copied into the active notebook; images are inserted inline and other files become links.
- Notebook export and restore as a portable ZIP archive. Replaced data is kept in a backup folder.

Specialized previews such as an in-note video player, search, and internal document previews are not implemented yet.
Undo history is limited to the current note-editing session and is not retained after closing or switching notes.
Moving nodes in the tree with the mouse (drag-and-drop) is planned.

The File menu keeps up to 10 recently opened notebooks for quick access.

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
