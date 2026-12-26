"""Small standalone, row-based booru download queue."""
import queue
import json
from pathlib import Path
from file_io import atomic_write_json, atomic_write_text
import threading
import tkinter as tk
from tkinter import messagebox, scrolledtext, filedialog
from tkinter import font as tkfont

import ttkbootstrap as ttk
from ttkbootstrap.dialogs import Querybox, Messagebox
try:
    from ttkbootstrap.widgets.scrolled import ScrolledFrame
except ImportError:
    from ttkbootstrap.scrolled import ScrolledFrame

from booru_downloader import DatasetCountError, DownloadJob, ImageIndex, failure_reason, gap_tag, parse_blacklist, run_job, query_rating, query_official_art, SCORE_FILTER
from runtime_config import PROJECT_DIR
import caption_queue
from character_discovery import CharacterOptions, discover, search_rows, character_tags_text
from danbooru_client import request_context
from ui_widgets import disable_scroll_changes

SETTINGS_FILE = PROJECT_DIR / "data" / "caches" / "downloader_settings.json"


def minimum_score_filter(value):
    """Turn an optional minimum-score number into a search metatag."""
    value = value.strip()
    if not value:
        return ''
    try:
        return f'score:>={int(value)}'
    except ValueError:
        raise ValueError('Minimum score must be a whole number, or blank.') from None


def row_is_finished(row):
    status = row.get('status', '')
    return status == 'Finished' or status.startswith('Finished:')


def search_identity(row):
    """Compare equivalent single-character searches regardless of token order."""
    source, query = row['source'], row['tags']
    try:
        tag = gap_tag(source, query).lower()
        score = tuple(sorted(token.casefold() for token in query.split() if SCORE_FILTER.fullmatch(token)))
        return source, tag, query_rating(query), score, query_official_art(query)
    except ValueError:
        return source, ' '.join(query.lower().split())


def download_job_from_row(row, blacklist):
    tags = row['tags'].strip()
    if not tags:
        raise ValueError('Search tags are empty.')
    if row['source'] not in ('Danbooru', 'Gelbooru'):
        raise ValueError('Choose Danbooru or Gelbooru.')
    try:
        target = int(row.get('target', '').strip())
        if target < 1:
            raise ValueError()
    except (ValueError, TypeError):
        raise ValueError('Target image count must be a positive whole number.') from None
    gap_tag(row['source'], tags)
    return DownloadJob(row['source'], tags, blacklist=blacklist, target_count=target)



class DownloaderGUI:
    def __init__(self, root, settings_file=SETTINGS_FILE, can_start=None):
        self.root = root
        self.settings_file = Path(settings_file)
        self.can_start = can_start or (lambda automatic: True)
        self.rows = {}
        self.loading_editor = False
        self.cell_edit = None
        self.events = queue.Queue()
        self.cancel = threading.Event()
        self.running = False
        self.closing = False
        self.poll_job = None
        self.close_job = None
        self.discovery_running = False
        self.discovery_cancel = threading.Event()
        self.character_results = []
        root.title("VLCaptioner — Image downloader")
        root.geometry("1040x820")
        root.minsize(860, 680)
        frame = ttk.Frame(root, padding=18)
        frame.pack(fill="both", expand=True)
        header = ttk.Frame(frame)
        header.pack(fill="x", pady=(0, 14))
        ttk.Label(header, text="Image downloader", font=("Segoe UI", 21, "bold")).pack(anchor="w")
        ttk.Label(header, text="Queue searches from Danbooru and Gelbooru. Originals and tags are saved to images/.",
                  bootstyle="secondary", wraplength=800).pack(anchor="w", pady=(4, 0))

        notebook = ttk.Notebook(frame)
        notebook.pack(fill="both", expand=True)
        search_page = ttk.Frame(notebook, padding=12)
        settings_page = ttk.Frame(notebook, padding=12)
        notebook.add(search_page, text="Search queue")
        notebook.add(settings_page, text="Filters & captioning")
        self.search_notebook = notebook
        self.search_page = search_page
        self.settings_page = settings_page
        self.build_character_tab(notebook)

        row_tools = ttk.Frame(search_page)
        row_tools.pack(fill="x", pady=(0, 8))
        self.add_button = ttk.Button(row_tools, text="Add search", command=self.new_row, bootstyle="primary")
        self.add_button.pack(side="left")
        self.remove_button = ttk.Button(row_tools, text="Remove selected", command=self.remove_selected, bootstyle="secondary-outline")
        self.remove_button.pack(side="left", padx=8)
        self.remove_all_button = ttk.Button(row_tools, text='Remove all', command=self.remove_all, bootstyle='danger-outline')
        self.remove_all_button.pack(side='left')
        self.row_count = tk.StringVar()
        ttk.Label(row_tools, textvariable=self.row_count, bootstyle="secondary").pack(side="right")
        table_panel = ttk.Frame(search_page)
        table_panel.pack(fill="both", expand=True)
        table_panel.rowconfigure(0, weight=1)
        table_panel.columnconfigure(0, weight=1)
        ttk.Style().configure("DownloadRows.Treeview",
                              rowheight=max(30, tkfont.nametofont("TkDefaultFont").metrics("linespace") + 10))
        self.table = ttk.Treeview(table_panel, columns=("source", "tags", "target", "status"),
                                 show="headings", selectmode="extended", height=7,
                                 style="DownloadRows.Treeview")
        for column, title, width in (("source", "Source", 110), ("tags", "Search tags", 430), ("target", "Target image count", 160), ('status', 'Status', 210)):
            self.table.heading(column, text=title)
            self.table.column(column, width=width, minwidth=80, stretch=column == "tags")
        self.table.grid(row=0, column=0, sticky="nsew")
        self.running_row_font = tkfont.nametofont('TkDefaultFont').copy()
        self.running_row_font.configure(weight='bold')
        self.table.tag_configure('running', font=self.running_row_font)
        scrollbar = ttk.Scrollbar(table_panel, orient="vertical", command=lambda *args: (self.finish_cell_edit(), self.table.yview(*args)))
        horizontal = ttk.Scrollbar(table_panel, orient="horizontal", command=lambda *args: (self.finish_cell_edit(), self.table.xview(*args)))
        self.table.configure(yscrollcommand=scrollbar.set, xscrollcommand=horizontal.set)
        scrollbar.grid(row=0, column=1, sticky="ns")
        horizontal.grid(row=1, column=0, sticky="ew")
        self.table.bind("<<TreeviewSelect>>", self.select_row)
        self.table.bind("<Delete>", lambda event: self.remove_selected())
        self.table.bind('<Double-1>', self.edit_clicked_cell)
        self.table.bind('<Button-1>', lambda event: self.finish_cell_edit_on_navigation(event))
        self.table.bind('<F2>', self.edit_focused_cell)
        self.table.bind('<Configure>', lambda event: self.finish_cell_edit())
        self.table.bind('<MouseWheel>', self.finish_cell_edit_on_navigation)
        self.edit_source = tk.StringVar(value="Danbooru")
        self.edit_tags = tk.StringVar()
        self.edit_target = tk.StringVar()
        self.editor_widgets = [
            ttk.Combobox(self.table, textvariable=self.edit_source, values=("Danbooru", "Gelbooru"), state="readonly", width=12),
            ttk.Entry(self.table, textvariable=self.edit_tags),
            ttk.Entry(self.table, textvariable=self.edit_target, width=12),
        ]
        for widget in self.editor_widgets:
            widget.bind('<Return>', lambda event: self.finish_cell_key())
            widget.bind('<Escape>', lambda event: self.finish_cell_key(cancel=True))
            widget.bind('<Tab>', lambda event: self.next_edit_cell(1))
            widget.bind('<Shift-Tab>', lambda event: self.next_edit_cell(-1))
            widget.bind('<FocusOut>', self.finish_unfocused_cell)
        disable_scroll_changes(self.editor_widgets[0])
        self.editor_widgets[0].bind('<<ComboboxSelected>>', lambda event: self.finish_cell_edit())
        self.editor_hint = tk.StringVar(value="Select one search to edit. Changes are saved immediately to the row.")
        ttk.Label(search_page, textvariable=self.editor_hint, bootstyle="secondary", wraplength=800).pack(anchor='w', pady=(8, 0))
        for variable in (self.edit_source, self.edit_tags, self.edit_target):
            variable.trace_add("write", self.update_selected_row)
        ttk.Label(search_page, text="Double-click a cell or press F2 to edit. Enter saves; Esc cancels; Tab moves between cells. Use spaces between tags and underscores within tags. Ctrl / Shift selects multiple rows.",
                  bootstyle="secondary", wraplength=800).pack(anchor="w", pady=(8, 0))

        filters = ttk.Labelframe(settings_page, text="Tag blacklist", padding=12)
        filters.pack(fill="x", pady=(0, 12))
        self.blacklist = tk.StringVar()
        self.blacklist_entry = ttk.Entry(filters, textvariable=self.blacklist)
        self.blacklist_entry.pack(fill="x")
        ttk.Label(filters, text="Applies to every search. Separate whole tags with spaces, e.g. tall_image watermark comic. Any matching tag skips the image. Leave blank to allow all tags.",
                  wraplength=780, bootstyle="secondary").pack(anchor="w", pady=(8, 0))
        batching = ttk.Labelframe(settings_page, text="Automatic captioning", padding=12)
        batching.pack(fill="x", pady=(0, 12))
        self.auto_caption = tk.BooleanVar(value=False)
        self.batch_size = tk.StringVar(value="50")
        self.caption_toggle = ttk.Checkbutton(batching, text="Caption downloaded images automatically", variable=self.auto_caption,
                                              command=self.update_batch_controls, bootstyle="primary-round-toggle")
        self.caption_toggle.pack(anchor="w")
        batch_row = ttk.Frame(batching)
        batch_row.pack(fill="x", pady=10)
        ttk.Label(batch_row, text="Images per batch").pack(side="left", padx=(0, 8))
        self.batch_entry = ttk.Entry(batch_row, textvariable=self.batch_size, width=7, state="disabled")
        self.batch_entry.pack(side="left")
        ttk.Label(batching, text="Smaller batches give earlier results; larger batches reduce model switches. Leftover images form the final batch. Keep the Caption GUI open; use Options for caption settings and Queue for progress.",
                  wraplength=780, bootstyle="secondary").pack(anchor="w")
        help_panel = ttk.Labelframe(settings_page, text="How download targets work", padding=12)
        help_panel.pack(fill="x")
        ttk.Label(help_panel, text="Target image count is the desired total of matching images in images/ and done/. Downloads fill the missing amount and stop when the target is covered or results run out. Duplicates, blacklisted posts and failed downloads do not consume the target. Use one character/tag per row, optionally filtered by rating and minimum score. Enable automatic captioning to send downloads through to done/.",
                  wraplength=780, justify="left").pack(anchor="w")

        controls = ttk.Frame(frame)
        controls.pack(fill="x", pady=(12, 8))
        self.start_button = ttk.Button(controls, text="Start downloads", command=self.start, bootstyle="success")
        self.start_button.pack(side="left")
        self.stop_button = ttk.Button(controls, text="Stop", command=self.stop, state="disabled", bootstyle="danger-outline")
        self.stop_button.pack(side="left", padx=8)
        self.status = tk.StringVar(value="Ready")
        ttk.Label(controls, textvariable=self.status, wraplength=650).pack(side="left", padx=8, fill="x", expand=True)
        activity = ttk.Labelframe(frame, text="Activity", padding=8)
        activity.pack(fill="both", pady=(0, 4))
        self.log = scrolledtext.ScrolledText(activity, height=6, state="disabled", wrap="word", relief="flat", font=("Consolas", 9))
        self.log.pack(fill="both", expand=True)
        self.apply_theme()
        ttk.Label(frame, text="Searches and settings are remembered. Downloads start only when you click Start downloads.",
                  bootstyle="secondary", wraplength=900).pack(anchor="w", pady=(4, 0))
        self._disk_settings = None
        self.restore_settings()
        self._saved_state = self._settings_state()
        self.update_batch_controls()
        if self.rows:
            self.table.selection_set(next(iter(self.rows)))
        self.select_row()
        self.update_row_count()
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.poll_job = root.after(100, self.poll)

    def build_character_tab(self, notebook):
        tab = ttk.Frame(notebook, padding=8)
        notebook.add(tab, text='Missing characters')
        page = ScrolledFrame(tab, autohide=True, height=360, padding=8)
        page.pack(fill='both', expand=True)
        ttk.Label(page, text='Find new character tags', font=('Segoe UI', 16, 'bold')).pack(anchor='w')
        ttk.Label(page, text='Discover Danbooru character tags created on or after the date (UTC). '
                  'Compare unique images in images/ and done/. Add searches without starting downloads.',
                  wraplength=780).pack(anchor='w', pady=(8, 16))
        fields = ttk.Frame(page)
        fields.pack(fill='x')
        defaults = {'since': '2025-01-01', 'oldest_post_since': '', 'min_posts': '100',
                    'source': 'Both', 'scope': 'Below target', 'score_filter': '',
                    'rating_g': '50', 'rating_s': '50', 'rating_q': '50', 'rating_e': '50',
                    'official_art_enabled': 'no', 'official_art_target': '10', 'exclude_variants': 'no'}
        self.character_fields = {key: tk.StringVar(value=value) for key, value in defaults.items()}
        for index, (key, title, choices) in enumerate((
                ('since', 'Tag created on/after (YYYY-MM-DD)', None),
                ('oldest_post_since', 'Oldest image on/after (optional, YYYY-MM-DD)', None),
                ('min_posts', 'Minimum posts on Danbooru', None),
                ('score_filter', 'Minimum score (optional number, e.g. 5)', None),
                ('source', 'Queue download sources', ('Danbooru', 'Gelbooru', 'Both')),
                ('scope', 'Characters to include', ('Absent only', 'Below target')))):
            ttk.Label(fields, text=title).grid(row=index, column=0, sticky='w', pady=6, padx=(0, 18))
            widget = (ttk.Combobox(fields, textvariable=self.character_fields[key], values=choices, state='readonly')
                      if choices else ttk.Entry(fields, textvariable=self.character_fields[key]))
            widget.grid(row=index, column=1, sticky='ew', pady=6)
            if choices:
                disable_scroll_changes(widget)
        fields.columnconfigure(1, weight=1)
        ttk.Checkbutton(page, text='Exclude likely outfit/variant tags (character implications)',
                        variable=self.character_fields['exclude_variants'], onvalue='yes', offvalue='no').pack(anchor='w', pady=(8, 0))
        ttk.Label(page, text='Not definitive: implications can be missing, so variants may still appear. '
                  'Character parents can also be umbrella identities, so valid main tags may be excluded. '
                  'This only skips tags with an active implication to another Character tag.',
                  wraplength=780, bootstyle='warning').pack(anchor='w', pady=(4, 0))
        official = ttk.Frame(page)
        official.pack(fill='x', pady=(10, 0))
        ttk.Checkbutton(official, text='Add official art row (Danbooru, all ratings), target:',
                        variable=self.character_fields['official_art_enabled'],
                        onvalue='yes', offvalue='no').pack(side='left', padx=(0, 12))
        widget = ttk.Entry(official, textvariable=self.character_fields['official_art_target'], width=10)
        widget.pack(side='left')
        ratings = ttk.Labelframe(page, text='Target images per character and rating (0 skips that rating)', padding=8)
        ratings.pack(fill='x', pady=(10, 0))
        for index, (rating, label) in enumerate(zip('gsqe', ('General', 'Sensitive', 'Questionable', 'Explicit'))):
            ttk.Label(ratings, text=label).grid(row=0, column=index, sticky='w', padx=6)
            widget = ttk.Entry(ratings, textvariable=self.character_fields[f'rating_{rating}'], width=10)
            widget.grid(row=1, column=index, sticky='ew', padx=6)
            ratings.columnconfigure(index, weight=1)
        actions = ttk.Frame(page)
        actions.pack(fill='x', pady=(10, 0))
        self.discover_button = ttk.Button(actions, text='Find and add missing characters', command=self.start_discovery)
        self.discover_button.pack(side='left')
        self.discovery_stop = ttk.Button(actions, text='Cancel search', command=self.stop_discovery, state='disabled')
        self.discovery_stop.pack(side='left', padx=8)
        self.add_character_button = ttk.Button(actions, text='Add character', command=self.add_character)
        self.add_character_button.pack(side='left')
        exports = ttk.Frame(page)
        exports.pack(fill='x', pady=(8, 0))
        ttk.Button(exports, text='Export last results as JSON', command=self.export_characters).pack(side='left')
        ttk.Button(exports, text='Export character tags as TXT', command=self.export_character_tags).pack(side='left', padx=8)
        self.discovery_status = tk.StringVar(value='Ready. Existing queue rows are kept; duplicate searches are skipped.')
        ttk.Label(page, textvariable=self.discovery_status, wraplength=780).pack(anchor='w', pady=16)

    def character_options(self, discovery=True):
        values = {key: value.get().strip() for key, value in self.character_fields.items()}
        official_target = int(values['official_art_target']) if values['official_art_enabled'] == 'yes' else 0
        ratings = tuple(int(values[f'rating_{r}']) for r in 'gsqe')
        return CharacterOptions(
            since=values['since'] if discovery else '2025-01-01',
            min_posts=int(values['min_posts']) if discovery else 1,
            target=sum(ratings) + official_target, source=values['source'],
            scope=values['scope'] if discovery else 'Below target',
            score_filter=minimum_score_filter(values['score_filter']), rating_targets=ratings,
            exclude_variants=values['exclude_variants'] == 'yes' if discovery else False,
            oldest_post_since=values['oldest_post_since'] if discovery else '',
            official_art_target=official_target)

    def add_character(self):
        if self.running or self.discovery_running or self.closing:
            return
        name = Querybox.get_string(title='Add character', prompt=
            'Enter one character tag, e.g. anis_(nikke).\n'
            'Uses current sources, rating targets, minimum score and official art option.\n'
            'Adds directly; discovery date, post-count and variant filters are bypassed.', parent=self.root)
        if name is None or self.running or self.discovery_running or self.closing:
            return
        try:
            name = name.strip().lower().replace(r'\_', '_').replace(r'\(', '(').replace(r'\)', ')')
            if (not name or any(c.isspace() or c in ':*?\\' for c in name)
                    or name.startswith(('-', '~'))):
                raise ValueError('Enter a single character tag, without search filters or wildcards.')
            options = self.character_options(discovery=False)
        except (ValueError, TypeError) as error:
            Messagebox.show_error(title='Add character', message=str(error), parent=self.root)
            return
        self.discovery_cancel.clear()
        result = dict(name=name, target=options.target, score_filter=options.score_filter,
                      rating_targets={rating: target for rating, target in zip('gsqe', options.rating_targets) if target},
                      official_art_target=options.official_art_target)
        self.add_character_results([result], options.source, remember_results=False)

    def start_discovery(self):
        if self.running or self.discovery_running or self.closing:
            return
        try:
            options = self.character_options()
        except (ValueError, TypeError):
            messagebox.showerror('Missing characters', 'Enter valid YYYY-MM-DD dates (oldest image date cannot be in the future), positive minimum posts, nonnegative rating and official art targets (at least one above zero), and an optional whole-number minimum score such as 5.', parent=self.root)
            return
        if self.save_settings() is False:
            self.discovery_status.set('Search not started: discovery settings could not be saved. Fix disk space or permissions, then retry.')
            return
        self.discovery_cancel.clear()
        self.discovery_running = True
        self.update_action_controls()
        self.discovery_status.set('Searching Danbooru API character tags…')
        def work():
            phase = 'Requesting character tags'
            def report(text):
                nonlocal phase
                # Retry notices must not replace the request they refer to.
                if not text.startswith('Danbooru HTTP '):
                    phase = text
                self.events.put(('character_status', text))
                self.events.put(('log', text))
            try:
                with request_context(self.discovery_cancel, report):
                    results = discover(options, PROJECT_DIR, self.discovery_cancel, report)
                if results is not None and not self.discovery_cancel.is_set():
                    self.events.put(('characters', (results, options.source)))
                else:
                    self.events.put(('character_status', 'Search cancelled; queue unchanged.'))
            except Exception as error:
                if self.discovery_cancel.is_set():
                    self.events.put(('character_status', 'Search cancelled; queue unchanged.'))
                else:
                    message = str(error) if isinstance(error, DatasetCountError) else failure_reason(error)
                    message = f'Search failed; queue unchanged. {message} Last step: {phase}'
                    self.events.put(('character_status', message))
                    self.events.put(('log', message))
            finally:
                self.events.put(('character_finished', None))
        try:
            threading.Thread(target=work, daemon=True).start()
        except RuntimeError:
            self.events.put(('character_status', 'Could not start character search.'))
            self.events.put(('character_finished', None))

    def add_character_results(self, results, source, remember_results=True):
        if self.closing or self.discovery_cancel.is_set():
            return
        self.finish_cell_edit()
        if remember_results:
            self.character_results = results
        existing = {search_identity(row): identifier for identifier, row in self.rows.items()}
        blank_rows = iter(identifier for identifier, row in self.rows.items() if not row['tags'].strip())
        added = updated = 0
        for row in search_rows(results, source):
            key = search_identity(row)
            if key in existing:
                identifier = existing[key]
                previous = self.rows[identifier]
                # Refresh targets of searches owned by this feature, while
                # preserving manually entered rows and their custom targets.
                if previous.get('character_generated') and previous['target'] != row['target']:
                    previous['target'] = row['target']
                    self.set_row_status(identifier, 'Queued')
                    updated += 1
                continue
            blank = next(blank_rows, None)
            if blank is None:
                identifier = self.add_row(row['source'], row['tags'], row['target'])
            else:
                identifier = blank
                self.rows[blank] = row
                self.refresh_row(blank)
            self.rows[identifier]['character_generated'] = True
            existing[key] = identifier
            added += 1
        self.update_row_count()
        self.select_row()
        if self.save_settings() is False:
            self.discovery_status.set('Queue updated in memory, but could not be saved. Keep this window open; fix disk space or permissions before closing.')
            return
        self.discovery_status.set(f'{len(results):,} characters; added {added:,} searches, updated {updated:,} targets. Review Search queue, then start downloads.')

    def export_characters(self):
        if not self.character_results:
            messagebox.showinfo('Missing characters', 'Complete a character search first.', parent=self.root)
            return
        results = list(self.character_results)
        filename = filedialog.asksaveasfilename(parent=self.root, defaultextension='.json',
                                              filetypes=[('JSON', '*.json')], initialfile='missing_characters.json')
        if filename:
            try:
                atomic_write_json(Path(filename), results, ensure_ascii=False, indent=2, trailing_newline=True)
                self.discovery_status.set(f'Exported {len(results):,} character results to {filename}')
            except OSError:
                messagebox.showerror('Missing characters', 'Could not save the JSON file.', parent=self.root)

    def update_batch_controls(self):
        enabled = self.auto_caption.get() and not (self.running or self.closing)
        self.batch_entry.configure(state='normal' if enabled else 'disabled')

    def update_action_controls(self):
        idle = not (self.running or self.discovery_running or self.closing)
        for button in (self.start_button, self.discover_button, self.add_character_button):
            button.configure(state='normal' if idle else 'disabled')
        editable = not (self.running or self.closing)
        for widget in (self.add_button, self.caption_toggle, self.blacklist_entry):
            widget.configure(state='normal' if editable else 'disabled')
        can_stop = self.running and not self.cancel.is_set() and not self.closing
        can_cancel_search = self.discovery_running and not self.discovery_cancel.is_set() and not self.closing
        self.stop_button.configure(state='normal' if can_stop else 'disabled')
        self.discovery_stop.configure(state='normal' if can_cancel_search else 'disabled')
        self.update_batch_controls()
        self.set_row_controls(editable)

    def export_character_tags(self):
        if not self.character_results:
            messagebox.showinfo('Missing characters', 'Complete a character search first.', parent=self.root)
            return
        # Native file dialogs run a nested event loop. Capture this result set
        # before opening one, so a finishing search cannot change the export.
        results = list(self.character_results)
        text = character_tags_text(results)
        count = len({result['name'] for result in results})
        filename = filedialog.asksaveasfilename(parent=self.root, defaultextension='.txt',
                                              filetypes=[('Text files', '*.txt')], initialfile='character_tags.txt')
        if filename:
            try:
                atomic_write_text(Path(filename), text)
                self.discovery_status.set(f'Exported {count:,} character tags to {filename}')
            except OSError:
                messagebox.showerror('Missing characters', 'Could not save the TXT file.', parent=self.root)

    def apply_theme(self):
        colors = ttk.Style().colors
        self.log.configure(background=colors.inputbg, foreground=colors.inputfg,
                           insertbackground=colors.inputfg)

    def _settings_bytes(self):
        try:
            return self.settings_file.read_bytes()
        except FileNotFoundError:
            return None

    def restore_settings(self):
        try:
            self._disk_settings = self._settings_bytes()
            if self._disk_settings is None:
                self.add_row()
                return
            settings = json.loads(self._disk_settings)
            if not isinstance(settings, dict) or not isinstance(settings.get("auto_caption", False), bool):
                raise ValueError()
            rows = settings["rows"]
            blacklist = settings["blacklist"]
            if not isinstance(blacklist, str) or not isinstance(rows, list):
                raise ValueError()
            for row in rows:
                if (not isinstance(row, dict) or row.get("source") not in ("Danbooru", "Gelbooru")
                        or not isinstance(row.get("tags"), str)):
                    raise ValueError()
        except (OSError, ValueError, KeyError, TypeError):
            self._disk_settings = None
            self.add_row()
            self.status.set("Saved settings unavailable; using defaults")
            return
        if settings.get("blacklist_separator") != "spaces":
            blacklist = " ".join(blacklist.replace(",", " ").split())
        self.auto_caption.set(bool(settings.get("auto_caption", False)))
        self.batch_size.set(str(settings.get("batch_size", "50")))
        self.blacklist.set(blacklist)
        saved_characters = settings.get('character_discovery', {})
        if isinstance(saved_characters, dict):
            for key, variable in self.character_fields.items():
                if isinstance(saved_characters.get(key), str):
                    value = saved_characters[key]
                    if key == 'score_filter' and value.lower().startswith('score:>='):
                        value = value[len('score:>='):]
                    variable.set(value)
        for row in rows:
            target = str(row.get('target', '')).strip()
            if not target:
                legacy = str(row.get('limit', '')).strip()
                target = legacy if legacy.isdecimal() and int(legacy) > 0 else '200'
            identifier = self.add_row(row["source"], row["tags"], target)
            if row.get('character_generated') is True:
                self.rows[identifier]['character_generated'] = True
            saved_status = row.get('status')
            if isinstance(saved_status, str):
                self.set_row_status(identifier, 'Interrupted' if saved_status.startswith('Running') else saved_status)

    def _settings_state(self):
        return {
            "auto_caption": self.auto_caption.get(),
            "batch_size": self.batch_size.get(),
            "blacklist_separator": "spaces",
            "blacklist": self.blacklist.get(),
            "rows": [row.copy() for row in self.rows.values()],
            "character_discovery": {key: value.get() for key, value in self.character_fields.items()},
        }

    def save_settings(self):
        settings = self._settings_state()
        try:
            current = self._settings_bytes()
            if current != self._disk_settings:
                if self.closing and settings == self._saved_state:
                    return True  # An idle window must not undo an external queue edit.
                if not messagebox.askyesno(
                    "Image downloader",
                    "The saved queue changed outside this window or could not be loaded. "
                    "Replace it with this window's searches and settings?",
                    parent=self.root, default="no",
                ):
                    return False
            lock = caption_queue.file_lock(self.settings_file.with_suffix(".lock"))
            if lock is None:
                self.status.set("Another window is saving settings. Try again.")
                return False
            with lock:
                if current != self._settings_bytes():
                    self.status.set("Settings changed during save. Try again.")
                    return False
                written = atomic_write_json(
                    self.settings_file, settings, ensure_ascii=False, indent=2,
                    trailing_newline=True, newline="\n", prefix=".downloader-settings-",
                )
            self._saved_state = settings
            self._disk_settings = written.encode()
            return True
        except (OSError, UnicodeError):
            messagebox.showwarning("Image downloader", "Could not save downloader settings. Check folder permissions.", parent=self.root)
            return False

    def update_row_count(self):
        self.row_count.set(f"{len(self.rows):,} searches")

    def add_row(self, source_value="Danbooru", tags_value="", target_value="200"):
        identifier = self.table.insert("", "end", values=(source_value, tags_value, target_value, 'Queued'))
        self.rows[identifier] = dict(source=source_value, tags=tags_value, target=target_value)
        return identifier

    def refresh_row(self, identifier):
        row = self.rows[identifier]
        status = row.get('status', 'Queued')
        self.table.item(identifier, values=(row['source'], row['tags'], row['target'], status),
                        tags=('running',) if status.startswith('Running') else ())

    def set_row_status(self, identifier, status):
        if identifier in self.rows:
            if status == 'Queued':
                self.rows[identifier].pop('status', None)
            else:
                self.rows[identifier]['status'] = status
            self.refresh_row(identifier)

    def prepare_gap_download(self, tag):
        if self.running or self.closing:
            messagebox.showinfo('Image downloader', 'Wait for the current downloads to finish, then choose Download more again.', parent=self.root)
            return
        self.search_notebook.select(self.search_page)
        identifiers = []
        for source, modifier, target in (('Danbooru', 'order:score', '200'), ('Gelbooru', 'sort:score', '250')):
            query = f'{tag} {modifier}'
            identifier = next((key for key, row in self.rows.items() if not row['tags'].strip()), None)
            if identifier is None:
                identifier = self.add_row(source, query, target_value=target)
            else:
                self.rows[identifier] = dict(source=source, tags=query, target=target)
                self.set_row_status(identifier, 'Queued')
            identifiers.append(identifier)
        identifier = identifiers[0]
        self.table.selection_set(identifier)
        self.table.see(identifier)
        self.select_row()
        self.auto_caption.set(True)
        self.update_batch_controls()
        self.update_row_count()
        self.status.set('Set the target image count for images/ and done/, then click Start downloads.')
        self.begin_cell_edit(identifier, 2)

    def new_row(self):
        if self.running or self.closing:
            return
        identifier = self.add_row()
        self.table.selection_set(identifier)
        self.table.see(identifier)
        self.select_row()
        self.begin_cell_edit(identifier, 1)
        self.update_row_count()

    def edit_clicked_cell(self, event):
        if self.table.identify_region(event.x, event.y) != 'cell':
            return
        identifier = self.table.identify_row(event.y)
        column = int(self.table.identify_column(event.x)[1:]) - 1
        self.begin_cell_edit(identifier, column)
        return 'break'

    def edit_focused_cell(self, event=None):
        selected = self.table.selection()
        if len(selected) == 1:
            self.begin_cell_edit(selected[0], 1)
        return 'break'

    def begin_cell_edit(self, identifier, column):
        self.finish_cell_edit()
        if self.running or self.closing or identifier not in self.rows or column not in range(3):
            return False
        self.table.selection_set(identifier)
        self.table.focus(identifier)
        self.select_row()
        self.table.see(identifier)
        self.root.update_idletasks()
        bounds = self.table.bbox(identifier, ('source', 'tags', 'target')[column])
        if not bounds:
            return False
        self.cell_edit = (identifier, column, dict(self.rows[identifier]))
        widget = self.editor_widgets[column]
        x, y, width, height = bounds
        widget.place(x=x, y=y, width=width, height=height)
        widget.focus_set()
        widget.selection_range(0, 'end')
        return True

    def finish_cell_edit(self, cancel=False):
        if self.cell_edit is None:
            return 'break'
        identifier, column, original = self.cell_edit
        self.cell_edit = None
        self.editor_widgets[column].place_forget()
        if cancel and identifier in self.rows:
            self.rows[identifier] = original
            self.refresh_row(identifier)
            self.select_row()
        elif identifier in self.rows and self.rows[identifier] != original:
            self.save_settings()
        return 'break'

    def finish_unfocused_cell(self, event):
        if self.cell_edit and self.editor_widgets[self.cell_edit[1]] is event.widget:
            self.finish_cell_edit()

    def finish_cell_edit_on_navigation(self, event):
        self.finish_cell_edit()
        # Let the Treeview class binding select rows, resize columns or scroll.

    def finish_cell_key(self, cancel=False):
        self.finish_cell_edit(cancel=cancel)
        self.table.focus_set()
        return 'break'

    def next_edit_cell(self, direction):
        if self.cell_edit is None:
            return 'break'
        identifier, column, _ = self.cell_edit
        self.finish_cell_edit()
        for offset in range(1, 4):
            if self.begin_cell_edit(identifier, (column + direction * offset) % 3):
                break
        return 'break'

    def select_row(self, event=None):
        selected = self.table.selection()
        if self.cell_edit and selected != (self.cell_edit[0],):
            self.finish_cell_edit()
        row = self.rows.get(selected[0]) if len(selected) == 1 else None
        self.loading_editor = True
        try:
            self.edit_source.set(row["source"] if row else "Danbooru")
            self.edit_tags.set(row["tags"] if row else "")
            self.edit_target.set(row.get("target", "") if row else "")
        finally:
            self.loading_editor = False
        if not row:
            self.editor_hint.set("Select one search to edit." if not selected else
                                 f"{len(selected):,} searches selected. Choose one to edit, or remove the selection.")
        else:
            self.editor_hint.set("Target image count is the desired total of matching images in images/ and done/." if self.edit_target.get().strip() else
                                 "Enter a positive target before starting downloads.")
        self.set_row_controls(not self.running and not self.closing)

    def update_selected_row(self, *args):
        if self.loading_editor or self.running or self.closing:
            return
        selected = self.table.selection()
        if len(selected) != 1 or selected[0] not in self.rows:
            return
        row = self.rows[selected[0]]
        values = dict(source=self.edit_source.get(), tags=self.edit_tags.get(), target=self.edit_target.get())
        if all(row.get(key) == value for key, value in values.items()):
            return
        row.pop('character_generated', None)
        row.update(values)
        self.set_row_status(selected[0], 'Queued')
        self.editor_hint.set("Target image count is the desired total of matching images in images/ and done/." if row["target"].strip() else
                             "Enter a positive target before starting downloads.")
        self.set_row_controls(True)

    def remove_selected(self):
        self.remove_rows(self.table.selection())

    def remove_all(self):
        self.remove_rows(tuple(self.rows))

    def remove_rows(self, identifiers):
        if self.running or self.closing or not identifiers:
            return
        self.finish_cell_edit()
        for identifier in identifiers:
            del self.rows[identifier]
        self.table.delete(*identifiers)
        if self.rows:
            self.table.selection_set(next(iter(self.rows)))
        self.select_row()
        self.update_row_count()
        self.save_settings()

    def set_row_controls(self, enabled):
        selected = self.table.selection()
        self.remove_button.configure(state="normal" if enabled and selected else "disabled")
        self.remove_all_button.configure(state='normal' if enabled and self.rows else 'disabled')
        editable = enabled and len(selected) == 1
        for index, widget in enumerate(self.editor_widgets):
            widget.configure(state=("readonly" if index == 0 else "normal") if editable else "disabled")

    def start(self):
        if self.running or self.discovery_running or self.closing:
            return
        self.finish_cell_edit()
        if not self.can_start(self.auto_caption.get()):
            self.status.set("Wait for captioning or copy / move to finish before downloading.")
            return
        try:
            size = int(self.batch_size.get()) if self.auto_caption.get() else 50
            if size < 1:
                raise ValueError()
        except ValueError:
            self.search_notebook.select(self.settings_page)
            self.batch_entry.focus_set()
            messagebox.showerror('Image downloader', 'Images per batch must be a positive whole number.', parent=self.root)
            return
        blacklist = parse_blacklist(self.blacklist.get())
        jobs = []
        pending_numbers = []
        for index, (identifier, row) in enumerate(self.rows.items(), 1):
            if row_is_finished(row):
                continue
            try:
                jobs.append(download_job_from_row(row, blacklist))
                pending_numbers.append(index)
            except ValueError as error:
                self.search_notebook.select(self.search_page)
                self.table.selection_set(identifier)
                self.table.see(identifier)
                self.select_row()
                messagebox.showerror('Image downloader',
                                     f"Row {index} ({row['source']}): {row['tags']}\n\n{error}", parent=self.root)
                return
        if not jobs:
            if self.rows:
                self.status.set('All rows are finished. Edit a row to queue it again.')
                return
            messagebox.showerror('Image downloader', 'Add at least one download row.', parent=self.root)
            return
        self.active_row_ids = tuple(self.rows)
        self.active_row_numbers = tuple(pending_numbers)
        for number in pending_numbers:
            self.set_row_status(self.active_row_ids[number - 1], 'Queued')
        if self.save_settings() is False:
            self.status.set('Downloads not started: queue settings could not be saved. Fix disk space or permissions, then retry.')
            return
        self.caption_batches = self.auto_caption.get()
        self.chunk_size = size
        self.running = True
        self.cancel.clear()
        self.update_action_controls()
        self.status.set("Downloading…")
        try:
            threading.Thread(target=self.work, args=(jobs,), daemon=True).start()
        except RuntimeError:
            self.events.put(("log", "Could not start the download worker. Try again."))
            self.events.put(("finished", "Could not start downloads"))

    def work(self, jobs):
        had_errors = False
        batch_id = None
        batch_count = 0
        batch_handle = None
        batch_folder = None
        download_handle = None
        try:
            download_handle = caption_queue.downloader_lock()
            if download_handle is None:
                had_errors = True
                self.events.put(("log", "Another downloader is already running. Wait for it to finish, then start again."))
                return
            images, done = PROJECT_DIR / "images", PROJECT_DIR / "done"
            self.events.put(("log", "Scanning local image folders for existing MD5 filenames…"))
            known = ImageIndex(images, done)
            self.events.put(("log", f"Found {len(known)} existing MD5 images in local image folders."))
            def received(path):
                nonlocal batch_id, batch_count, batch_handle
                batch_count += 1
                try:
                    caption_queue.update(batch_id, "Downloading", batch_count)
                    if batch_count >= self.chunk_size:
                        caption_queue.update(batch_id, "Waiting", batch_count)
                except (OSError, caption_queue.sqlite3.Error) as error:
                    raise caption_queue.QueueSubmissionError() from error
                if batch_count >= self.chunk_size:
                    batch_handle.close()
                    batch_handle = None
                    batch_id = None
                    batch_count = 0

            def destination():
                nonlocal batch_id, batch_folder, batch_handle
                if batch_id is None:
                    try:
                        batch_id, batch_folder, batch_handle = caption_queue.new_batch("Downloaded images", own_download=True)
                    except (OSError, caption_queue.sqlite3.Error) as error:
                        raise caption_queue.QueueSubmissionError() from error
                return batch_folder

            gap_progress = {}
            track_gap = any(job.target_count is not None for job in jobs)
            for position, job in enumerate(jobs, 1):
                row_numbers = getattr(self, 'active_row_numbers', ())
                index = row_numbers[position - 1] if position <= len(row_numbers) else position
                if self.cancel.is_set():
                    break
                self.events.put(("log", f"Row {index}: {job.source} — {job.tags}"))
                self.events.put(('row_status', (index, 'Running')))
                try:
                    row_log = lambda message: self.events.put(('log', f'Row {index}: {message}'))
                    with request_context(self.cancel, row_log):
                        counts = run_job(job, images, done, known, self.cancel,
                                         lambda count, stats: self.events.put(('row_progress', (index, count, stats['downloaded']))),
                                         log=row_log,
                                         on_download=received if self.caption_batches else None,
                                         destination=destination if self.caption_batches else None,
                                         **({'gap_progress': gap_progress} if track_gap else {}))
                    self.events.put(("log", f"Row {index}: " + ", ".join(f"{value} {key}" for key, value in counts.items())))
                    had_errors = had_errors or bool(counts["failed"])
                    state = 'Stopped' if self.cancel.is_set() else 'Finished with errors' if counts['failed'] else 'Finished'
                    self.events.put(('row_status', (index, f"{state}: {counts['downloaded']} downloaded")))
                except Exception as error:
                    self.events.put(('row_status', (index, 'Stopped' if self.cancel.is_set() else 'Failed')))
                    had_errors = True
                    if isinstance(error, DatasetCountError):
                        self.events.put(('log', f'Downloads stopped: {error}'))
                        break
                    if isinstance(error, caption_queue.QueueSubmissionError):
                        self.events.put(("log", "Downloads stopped because the caption queue could not be saved. "
                                         "Check disk space and folder permissions before starting again."))
                        break
                    if self.cancel.is_set():
                        self.events.put(('log', f'Row {index}: stopped by user.'))
                        break
                    # Network errors may include authenticated URLs. Never log them.
                    self.events.put(("log", f"Row {index} failed: {failure_reason(error)}"))
        except Exception:
            had_errors = True
            self.events.put(("log", "Could not scan image folders. Check folder permissions."))
        finally:
            try:
                if batch_id is not None:
                    caption_queue.update(batch_id, "Waiting" if batch_count else "Cancelled", batch_count)
            except (OSError, caption_queue.sqlite3.Error):
                had_errors = True
                self.events.put(("log", "Could not submit the final batch. Reopen the Caption GUI to recover its files."))
            finally:
                if batch_handle:
                    batch_handle.close()
                if download_handle:
                    download_handle.close()
            self.events.put(("finished", "Stopped" if self.cancel.is_set() else
                             "Finished with errors — see log" if had_errors else "Finished"))

    def stop(self):
        self.cancel.set()
        self.status.set("Stopping…")
        self.update_action_controls()

    def stop_discovery(self):
        self.discovery_cancel.set()
        self.discovery_status.set('Cancelling search…')
        self.update_action_controls()

    def poll(self):
        self.poll_job = None
        checkpoint_rows = False
        try:
            # Bound each batch so log traffic cannot starve Stop or window events.
            for _ in range(200):
                kind, value = self.events.get_nowait()
                if kind in ('row_status', 'row_progress'):
                    index = value[0]
                    identifiers = getattr(self, 'active_row_ids', ())
                    if kind == 'row_progress':
                        text = f'Running: {value[2]} downloaded'
                        self.status.set(f'Row {index}: {value[1]} API posts checked; {value[2]} downloaded')
                    else:
                        text = value[1]
                    if 0 < index <= len(identifiers):
                        identifier = identifiers[index - 1]
                        self.set_row_status(identifier, text)
                        if kind == 'row_status' and not text.startswith('Running'):
                            checkpoint_rows = True
                        if text == 'Running' and not self.closing:
                            self.table.see(identifier)
                    continue
                if kind == 'character_status':
                    self.discovery_status.set(value)
                    continue
                if kind == 'characters':
                    self.add_character_results(*value)
                    continue
                if kind == 'character_finished':
                    self.discovery_running = False
                    self.update_action_controls()
                    continue
                if kind == "log":
                    follow = self.log.yview()[1] >= 0.99
                    self.log.configure(state="normal")
                    self.log.insert("end", value + "\n")
                    line_count = int(self.log.index("end-1c").split(".")[0])
                    if line_count > 3000:
                        self.log.delete("1.0", f"{line_count - 3000 + 1}.0")
                    if follow:
                        self.log.see("end")
                    self.log.configure(state="disabled")
                else:
                    self.status.set(value)
                if kind == "finished":
                    self.running = False
                    self.update_action_controls()
                    if self.closing:
                        continue
                    self.save_settings()
                    checkpoint_rows = False
        except queue.Empty:
            pass
        if checkpoint_rows:
            # Persist completed rows while later rows are still downloading.
            # Coalesce the batch instead of writing on every progress update.
            self.save_settings()
        self.poll_job = self.root.after(25 if not self.events.empty() else 100, self.poll)

    def close(self):
        if self.closing:
            return
        self.finish_cell_edit()
        self.closing = True
        self.update_action_controls()
        self.finish_close()

    def finish_close(self):
        self.close_job = None
        if self.running or self.discovery_running:
            if self.running:
                self.stop()
            self.discovery_cancel.set()
            self.close_job = self.root.after(100, self.finish_close)
        else:
            if self.save_settings() is False:
                # Keep the editable state available so a failed save can be
                # retried instead of silently losing the queue on destruction.
                self.closing = False
                self.update_action_controls()
                self.select_row()
                self.status.set('Settings were not saved. Your searches are still open.')
                return
            if self.poll_job is not None:
                self.root.after_cancel(self.poll_job)
                self.poll_job = None
            self.root.destroy()


def main():
    from gui import main as caption_main
    caption_main(initial_tool="download")


if __name__ == "__main__":
    main()
