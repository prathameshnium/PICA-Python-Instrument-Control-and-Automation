"""
Module: PE_plotter.py
Purpose: PE Hysteresis Plotter Utility (Part of PICA suite).
"""

import tkinter as tk
from tkinter import ttk, filedialog, scrolledtext, Canvas
import os
import re
import numpy as np  # column arrays for the parsed loops (pandas cost ~1.5 s at startup)
from datetime import datetime
from matplotlib.figure import Figure
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg, NavigationToolbar2Tk
import matplotlib as mpl

def _pica_logo_path(filename="UGC_DAE_CSR_NBG.png"):
    """Resolve a PICA logo via pica.logo with standalone walk-up fallback."""
    import os as _os
    import sys as _sys
    try:
        from pica.logo import resolve_logo_path
        path = resolve_logo_path(filename, start_file=globals().get("__file__"))
        if path:
            return path
    except Exception:
        pass
    base = getattr(_sys, "_MEIPASS", None)
    if base:
        for parts in (("pica", "assets", "LOGO", filename), ("assets", "LOGO", filename)):
            cand = _os.path.join(base, *parts)
            if _os.path.isfile(cand):
                return cand
    here = _os.path.dirname(_os.path.abspath(__file__)) if "__file__" in globals() else _os.getcwd()
    for _ in range(6):
        for parts in (("assets", "LOGO", filename), ("pica", "assets", "LOGO", filename)):
            cand = _os.path.join(here, *parts)
            if _os.path.isfile(cand):
                return cand
        parent = _os.path.dirname(here)
        if parent == here:
            break
        here = parent
    return ""


import importlib.util

# Pillow is only a fallback when pre-scaled PNGs are absent; avoid importing it at startup.
PIL_AVAILABLE = importlib.util.find_spec("PIL") is not None


class PEPlotterAppGUI:
    PROGRAM_VERSION = "2.2"
    
    # --- PICA Styling ---
    CLR_BG = '#B8A392'
    CLR_HEADER = '#E5DCD3'
    CLR_FG = '#2C2825'
    CLR_FRAME_BG = '#E5DCD3'
    CLR_INPUT_BG = '#F4EFEA'
    CLR_ACCENT_GREEN = '#B68B6E'
    CLR_ACCENT_BLUE = '#BA6B5E'
    CLR_ACCENT_GOLD = '#BA6B5E'
    CLR_CONSOLE_BG = '#E5DCD3'
    FONT_BASE = ('Segoe UI', 10)
    FONT_TITLE = ('Segoe UI', 12, 'bold')

    LOGO_FILE_PATH = _pica_logo_path()

    def __init__(self, root):
        self.root = root
        self.root.title(f"PICA PE Plotter Utility v{self.PROGRAM_VERSION}")
        self.root.geometry("1400x900")
        self.root.minsize(1100, 700)
        self.root.configure(bg=self.CLR_BG)

        self.active_filepath = None
        self.file_data_cache = {}  # {filepath: {'data': {column: np.ndarray}, 'metadata': dict}}
        self._layout_key = None    # what tight_layout was last computed for
        self.file_ui_elements = {} # {filepath: {'var': boolVar, 'chk': checkbutton, 'lbl': label, 'frame': frame}}
        self.logo_image = None
        self._pending_logs = []

        self.setup_styles()
        self.create_widgets()
        self.log("Welcome to the PICA PE Hysteresis Plotter Utility.")
        self.log("Click 'Add File(s)...' to load your .txt or .csv measurement files.")

    def setup_styles(self):
        self.style = ttk.Style(self.root)
        self.style.theme_use('clam')
        self.style.configure('.', background=self.CLR_BG, foreground=self.CLR_FG, font=self.FONT_BASE)
        self.style.configure('TFrame', background=self.CLR_BG)
        self.style.configure('TPanedWindow', background=self.CLR_BG)
        self.style.configure('TLabel', background=self.CLR_FRAME_BG, foreground=self.CLR_FG)
        self.style.configure('Header.TLabel', background=self.CLR_HEADER)
        self.style.configure('TButton', font=self.FONT_BASE, padding=(8, 5), foreground=self.CLR_ACCENT_GOLD, background=self.CLR_HEADER)
        self.style.map('TButton', background=[('active', self.CLR_ACCENT_GOLD), ('hover', self.CLR_ACCENT_GOLD)], 
                                  foreground=[('active', self.CLR_BG), ('hover', self.CLR_BG)])
        self.style.map('TCombobox', fieldbackground=[('readonly', self.CLR_INPUT_BG)])
        self.style.configure('TLabelframe', background=self.CLR_FRAME_BG, bordercolor=self.CLR_ACCENT_BLUE)
        self.style.configure('TLabelframe.Label', background=self.CLR_FRAME_BG, foreground=self.CLR_FG, font=self.FONT_TITLE)
        self.style.configure('Input.TFrame', background=self.CLR_INPUT_BG)

        mpl.rcParams.update({
            'font.family': 'Segoe UI', 'font.size': 11,
            'axes.titlesize': 14, 'axes.labelsize': 12,
            'figure.facecolor': self.CLR_BG, 'axes.facecolor': '#F4EFEA',
            'axes.edgecolor': self.CLR_FG, 'axes.labelcolor': self.CLR_FG,
            'text.color': self.CLR_FG, 'xtick.color': self.CLR_FG, 'ytick.color': self.CLR_FG
        })

    def create_widgets(self):
        # --- Header (PICA Style with Logo and Institute Name) ---
        header = tk.Frame(self.root, bg=self.CLR_HEADER)
        header.pack(side='top', fill='x', padx=1, pady=1)
        header.grid_columnconfigure(1, weight=1)

        left_header_frame = tk.Frame(header, bg=self.CLR_HEADER)
        left_header_frame.grid(row=0, column=0, sticky='w')
        font_title_main = ('Segoe UI', 14, 'bold')
        
        ttk.Label(left_header_frame, text="PE Hysteresis Plotter Utility", style='Header.TLabel', 
                  font=font_title_main, foreground=self.CLR_ACCENT_GOLD).pack(side='top', anchor='w', padx=20, pady=(10, 0))
        ttk.Label(left_header_frame, text="(Part of the PICA Suite)", style='Header.TLabel', 
                  font=('Segoe UI', 10, 'italic'), foreground=self.CLR_FG).pack(side='top', anchor='w', padx=20, pady=(0, 10))

        center_header_frame = tk.Frame(header, bg=self.CLR_HEADER)
        center_header_frame.grid(row=0, column=1, sticky='ew')
        
        logo_canvas = Canvas(center_header_frame, width=64, height=64, bg=self.CLR_HEADER, highlightthickness=0)
        logo_canvas.pack(side='left', pady=10)

        if self.LOGO_FILE_PATH and os.path.exists(self.LOGO_FILE_PATH):
            try:
                photo = None
                try:
                    from pica.logo import load_logo_photo
                    photo = load_logo_photo(logo_canvas, 64, self.LOGO_FILE_PATH)
                except Exception:
                    photo = None
                if photo is None:
                    stem, _ext = os.path.splitext(self.LOGO_FILE_PATH)
                    prescaled = f"{stem}_64.png"
                    if os.path.isfile(prescaled):
                        photo = tk.PhotoImage(file=prescaled, master=logo_canvas)
                if photo is None:
                    if PIL_AVAILABLE:
                        from PIL import Image, ImageTk
                        img = Image.open(self.LOGO_FILE_PATH).resize((64, 64), Image.Resampling.LANCZOS)
                        photo = ImageTk.PhotoImage(img, master=logo_canvas)
                    else:
                        photo = tk.PhotoImage(file=self.LOGO_FILE_PATH, master=logo_canvas)
                self.logo_image = photo
                logo_canvas.create_image(32, 32, image=self.logo_image)
            except Exception as e:
                self.log(f"Warning: Could not load logo. {e}")
                
        institute_frame = tk.Frame(center_header_frame, bg=self.CLR_HEADER)
        institute_frame.pack(side='left', padx=15)
        ttk.Label(institute_frame, text="UGC-DAE Consortium for Scientific Research", 
                  style='Header.TLabel', font=('Segoe UI', 16, 'bold')).pack(anchor='w')
        ttk.Label(institute_frame, text="Mumbai Centre", 
                  style='Header.TLabel', font=('Segoe UI', 14)).pack(anchor='w')

        # --- Main Layout ---
        main_pane = ttk.PanedWindow(self.root, orient='horizontal')
        main_pane.pack(fill='both', expand=True, padx=10, pady=10)

        left_panel = self._create_left_panel(main_pane)
        main_pane.add(left_panel, weight=1)

        right_panel = self._create_right_panel(main_pane)
        main_pane.add(right_panel, weight=4) # Higher weight to ensure plot takes most space

    def _create_left_panel(self, parent):
        panel = ttk.Frame(parent, width=350)
        panel.grid_columnconfigure(0, weight=1)
        panel.grid_rowconfigure(2, weight=1)

        # --- File Management ---
        file_frame = ttk.LabelFrame(panel, text="Data Sources")
        file_frame.grid(row=0, column=0, sticky='new', pady=5)
        file_frame.grid_columnconfigure(0, weight=1)

        btn_frame = ttk.Frame(file_frame)
        btn_frame.grid(row=0, column=0, sticky='ew', padx=10, pady=5)
        ttk.Button(btn_frame, text="Add File(s)...", command=self.browse_files).pack(side='left', fill='x', expand=True, padx=(0, 2))
        ttk.Button(btn_frame, text="Remove Selected", command=self.remove_selected_file).pack(side='left', fill='x', expand=True, padx=(2, 0))

        # Checkbox UI for files
        list_container = ttk.Frame(file_frame, style='TFrame')
        list_container.grid(row=1, column=0, sticky='nsew', padx=10, pady=(0, 10))
        
        file_canvas = tk.Canvas(list_container, bg=self.CLR_INPUT_BG, highlightthickness=0, height=150)
        scrollbar = ttk.Scrollbar(list_container, orient="vertical", command=file_canvas.yview)
        self.file_list_frame = ttk.Frame(file_canvas, style='Input.TFrame')
        
        file_canvas.create_window((0, 0), window=self.file_list_frame, anchor="nw")
        file_canvas.configure(yscrollcommand=scrollbar.set)
        file_canvas.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")
        self.file_list_frame.bind("<Configure>", lambda e: file_canvas.configure(scrollregion=file_canvas.bbox("all")))

        # --- Plot Parameters ---
        params_frame = ttk.LabelFrame(panel, text="Axes Selection")
        params_frame.grid(row=1, column=0, sticky='new', pady=5)
        params_frame.grid_columnconfigure(1, weight=1)

        ttk.Label(params_frame, text="X-Axis:").grid(row=0, column=0, sticky='w', padx=10, pady=5)
        self.x_col_cb = ttk.Combobox(params_frame, state='readonly')
        self.x_col_cb.bind("<<ComboboxSelected>>", self.plot_data)
        self.x_col_cb.grid(row=0, column=1, sticky='ew', padx=10, pady=5)

        ttk.Label(params_frame, text="Y-Axis:").grid(row=1, column=0, sticky='w', padx=10, pady=5)
        self.y_col_cb = ttk.Combobox(params_frame, state='readonly')
        self.y_col_cb.bind("<<ComboboxSelected>>", self.plot_data)
        self.y_col_cb.grid(row=1, column=1, sticky='ew', padx=10, pady=5)

        # --- Console / Metadata Log ---
        console_frame = ttk.LabelFrame(panel, text="Extracted Metadata & Logs")
        console_frame.grid(row=2, column=0, sticky='nsew', pady=5)
        self.console = scrolledtext.ScrolledText(console_frame, state='disabled', bg=self.CLR_CONSOLE_BG, fg=self.CLR_FG, font=('Consolas', 9), wrap='word', borderwidth=0)
        self.console.pack(fill='both', expand=True, padx=5, pady=5)

        if getattr(self, '_pending_logs', None):
            pending = list(self._pending_logs)
            self._pending_logs.clear()
            for msg in pending:
                self.log(msg)

        return panel

    def _create_right_panel(self, parent):
        panel = ttk.Frame(parent)
        # Using pack to make sure it fills the complete right side seamlessly
        container = ttk.LabelFrame(panel, text='Visualization')
        container.pack(fill='both', expand=True)

        self.figure = Figure(dpi=100)
        self.ax_main = self.figure.add_subplot(111)
        self.ax_main.set_title("No Data Loaded", fontweight='bold')
        self.ax_main.grid(True, linestyle='--', alpha=0.6)
        self.figure.tight_layout()

        self.canvas = FigureCanvasTkAgg(self.figure, container)
        self.canvas.get_tk_widget().pack(fill='both', expand=True, padx=5, pady=5)

        toolbar_frame = tk.Frame(container, bg=self.CLR_FRAME_BG)
        toolbar_frame.pack(fill='x', side='bottom', pady=(0, 5))
        toolbar = NavigationToolbar2Tk(self.canvas, toolbar_frame)
        toolbar.configure(background=self.CLR_FRAME_BG)
        for button in toolbar.winfo_children():
            button.config(background=self.CLR_FRAME_BG)
        toolbar.update()

        return panel

    def log(self, message):
        if not hasattr(self, 'console') or self.console is None:
            if not hasattr(self, '_pending_logs'):
                self._pending_logs = []
            self._pending_logs.append(message)
            return
        ts = datetime.now().strftime("%H:%M:%S")
        log_msg = f"[{ts}] {message}\n"
        self.console.config(state='normal')
        self.console.insert('end', log_msg)
        self.console.see('end')
        self.console.config(state='disabled')

    _APPLIED_VOLTS_RE = re.compile(
        r"^(?:(?:applied|max(?:imum)?|drive|peak)\s+)?volts\s*:", re.IGNORECASE
    )

    def parse_file_custom(self, filepath):
        """Custom parser to handle comments and extract metadata"""
        metadata = {
            'Measurement Date': 'Unknown',
            'Sample Area': 'Unknown',
            'Sample Thickness': 'Unknown',
            'Applied Voltage': 'Unknown',
            'Frequency (Hz)': 'Unknown'
        }
        
        data_lines = []
        is_data = False
        data_sep = None
        headers = []

        with open(filepath, 'r', encoding='utf-8-sig', errors='replace') as f:
            for line in f:
                line_clean = line.strip()
                if not line_clean: continue

                if not is_data:
                    if 'Sample Area' in line_clean:
                        metadata['Sample Area'] = line_clean.split(':')[-1].strip()
                    elif 'Sample Thickness' in line_clean:
                        metadata['Sample Thickness'] = line_clean.split(':')[-1].strip()
                    elif (self._APPLIED_VOLTS_RE.match(line_clean)
                          and 'offset' not in line_clean.lower()
                          and 'compliance' not in line_clean.lower()):
                        metadata['Applied Voltage'] = line_clean.split(':')[-1].strip()
                    elif 'Hysteresis Period' in line_clean:
                        try:
                            period_ms = float(line_clean.split(':')[-1].strip())
                            if period_ms != 0:
                                metadata['Frequency (Hz)'] = f"{1000.0 / period_ms:.1f}"
                        except ValueError: pass
                    elif 'Executed:' in line_clean:
                        metadata['Measurement Date'] = line_clean.split('Executed:')[-1].strip()
                    elif 'Stored:' in line_clean and metadata['Measurement Date'] == 'Unknown':
                        metadata['Measurement Date'] = line_clean.split('Stored:')[-1].strip()

                    if 'Point' in line_clean and ('Time' in line_clean or 'Drive' in line_clean):
                        data_sep = ',' if ',' in line_clean else '\t'
                        headers = [h.strip() for h in line_clean.split(data_sep)]
                        is_data = True
                    continue

                # Once inside the data table, reuse the exact header delimiter
                # and stop when a trailing non-numeric summary/footer begins.
                parts = line_clean.split(data_sep)
                if data_lines:
                    first = parts[0].strip()
                    if first not in self._NA_TOKENS:
                        try:
                            float(first)
                        except ValueError:
                            break
                if len(parts) >= 3:
                    data_lines.append(line_clean)

        data = {}
        if data_lines:
            rows = [line.split(data_sep) for line in data_lines]
            # Like a header-less CSV read: the first row fixes the column count,
            # short rows are padded with missing values, long rows are an error.
            n_cols = len(rows[0])
            for i, row in enumerate(rows):
                if len(row) > n_cols:
                    raise ValueError(f"Expected {n_cols} fields in data row {i + 1}, saw {len(row)}")
            names = headers if len(headers) == n_cols else list(range(n_cols))
            for c, name in enumerate(names):
                data[name] = self._column_array([row[c] if c < len(row) else '' for row in rows])

        return metadata, data

    # Tokens read as a missing value (the same set a pandas CSV read uses).
    _NA_TOKENS = frozenset(('', '#N/A', '#N/A N/A', '#NA', '-1.#IND', '-1.#QNAN', '-NaN', '-nan',
                            '1.#IND', '1.#QNAN', '<NA>', 'N/A', 'NA', 'NULL', 'NaN', 'None',
                            'n/a', 'nan', 'null'))

    @classmethod
    def _column_array(cls, tokens):
        """One column of text fields -> int64, float64 (NaN for missing) or object array."""
        missing = [t.strip() in cls._NA_TOKENS for t in tokens]
        if not any(missing):
            try:
                return np.array([int(t) for t in tokens], dtype=np.int64)
            except (ValueError, OverflowError):
                pass
        try:
            return np.array([np.nan if m else float(t) for t, m in zip(tokens, missing)],
                            dtype=np.float64)
        except ValueError:
            return np.array([np.nan if m else t for t, m in zip(tokens, missing)], dtype=object)

    def browse_files(self):
        filepaths = filedialog.askopenfilenames(
            title="Select Data File(s)",
            filetypes=(("Data Files", "*.txt *.csv"), ("All files", "*.*"))
        )
        if not filepaths: return

        for fp in filepaths:
            if fp not in self.file_data_cache:
                try:
                    metadata, data = self.parse_file_custom(fp)
                    if not data:
                        self.log(f"Warning: No tabular data found in {os.path.basename(fp)}")
                        continue

                    self.file_data_cache[fp] = {'data': data, 'metadata': metadata}
                    self._add_file_to_ui(fp)
                    
                    self.log(f"Loaded: {os.path.basename(fp)}")
                    self.log(f"  Date: {metadata['Measurement Date']}")
                    self.log(f"  Area: {metadata['Sample Area']} cm2 | Thick: {metadata['Sample Thickness']} um")
                    self.log(f"  Voltage: {metadata['Applied Voltage']} V | Freq: {metadata['Frequency (Hz)']} Hz\n")

                    self._update_dropdowns(list(data))
                    
                except Exception as e:
                    self.log(f"Error parsing {os.path.basename(fp)}: {e}")

        self.plot_data()

    def _add_file_to_ui(self, filepath):
        var = tk.BooleanVar(value=True)
        entry_frame = ttk.Frame(self.file_list_frame, style='Input.TFrame')
        entry_frame.pack(fill='x', expand=True, pady=1)

        chk = ttk.Checkbutton(entry_frame, variable=var, command=self.plot_data)
        chk.pack(side='left', padx=(5, 0))

        filename = os.path.basename(filepath)
        lbl = ttk.Label(entry_frame, text=filename, background=self.CLR_INPUT_BG, cursor="hand2")
        lbl.pack(side='left', fill='x', expand=True, padx=5)

        self.file_ui_elements[filepath] = {'var': var, 'chk': chk, 'lbl': lbl, 'frame': entry_frame}

    def remove_selected_file(self):
        paths_to_remove = [fp for fp, ui in self.file_ui_elements.items() if ui['var'].get()]
        for path in paths_to_remove:
            self.file_ui_elements[path]['frame'].destroy()
            del self.file_ui_elements[path]
            del self.file_data_cache[path]
            self.log(f"Removed: {os.path.basename(path)}")
        if self.file_data_cache:
            first_cols = list(next(iter(self.file_data_cache.values()))['data'])
            self._update_dropdowns(first_cols)
        else:
            self.x_col_cb['values'] = []
            self.y_col_cb['values'] = []
            self.x_col_cb.set('')
            self.y_col_cb.set('')
        self.plot_data()

    def _update_dropdowns(self, columns):
        current_x = self.x_col_cb.get()
        current_y = self.y_col_cb.get()

        self.x_col_cb['values'] = columns
        self.y_col_cb['values'] = columns

        if not columns:
            self.x_col_cb.set('')
            self.y_col_cb.set('')
            return
        if not current_x or current_x not in columns:
            default_x = next((c for c in columns if 'Voltage' in str(c) or 'Field' in str(c)), columns[0])
            self.x_col_cb.set(default_x)
        if not current_y or current_y not in columns:
            default_y = next((c for c in columns if 'Polarization' in str(c)), columns[1] if len(columns) > 1 else columns[0])
            self.y_col_cb.set(default_y)

    @staticmethod
    def _shorten_label(filename, max_len=32):
        """Truncates long filenames with a middle ellipsis, keeping the start and extension."""
        if len(filename) <= max_len:
            return filename
        stem, ext = os.path.splitext(filename)
        keep = max(max_len - len(ext) - 1, 8)
        head = (keep * 2) // 3
        tail = keep - head
        return f"{stem[:head]}…{stem[-tail:]}{ext}"

    def plot_data(self, event=None):
        self.ax_main.clear()
        self.ax_main.grid(True, linestyle='--', alpha=0.6)

        x_col = self.x_col_cb.get()
        y_col = self.y_col_cb.get()
        selected_filepaths = [fp for fp, ui in self.file_ui_elements.items() if ui['var'].get()]

        if not selected_filepaths or not x_col or not y_col:
            self.ax_main.set_title("Waiting for data selection...")
            self._layout_key = None
            self.canvas.draw_idle()
            return

        for filepath in selected_filepaths:
            data = self.file_data_cache[filepath]['data']
            filename = os.path.basename(filepath)

            if x_col in data and y_col in data:
                self.ax_main.plot(data[x_col], data[y_col], linewidth=1.5,
                                  label=self._shorten_label(filename))

        self.ax_main.set_xlabel(x_col, fontweight='bold')
        self.ax_main.set_ylabel(y_col, fontweight='bold')
        self.ax_main.set_title("PE Hysteresis Overlay", fontweight='bold')
        
        # Compact legend: small font, translucent frame, two columns when crowded, draggable
        handles = self.ax_main.get_legend_handles_labels()[0]
        if handles:
            leg = self.ax_main.legend(title="Sample Files", loc='best',
                                      fontsize=8, title_fontsize=9,
                                      framealpha=0.7,
                                      ncol=2 if len(handles) > 8 else 1)
            leg.set_draggable(True)

        # tight_layout is slow; redo it only when labels, the file set (tick widths)
        # or the window size change.
        layout_key = (x_col, y_col, tuple(selected_filepaths),
                      tuple(round(float(v), 3) for v in self.figure.get_size_inches()))
        if layout_key != self._layout_key:
            self._layout_key = layout_key
            self.figure.tight_layout()
        self.canvas.draw_idle()


if __name__ == '__main__':
    import multiprocessing
    multiprocessing.freeze_support()
    root = tk.Tk()
    app = PEPlotterAppGUI(root)
    root.mainloop()