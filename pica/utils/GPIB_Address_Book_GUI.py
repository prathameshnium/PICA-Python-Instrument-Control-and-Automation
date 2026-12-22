"""
Module: GPIB_Address_Book_GUI.py
Purpose: Standalone GPIB Address Book reference utility showing primary
         addresses 0-30 as an at-a-glance colour map and full details table.

Self-contained: zero dependency on pyvisa or pica.main_v2. Can be run directly
(`python pica/utils/GPIB_Address_Book_GUI.py`), spawned as a standalone module,
or opened as a Toplevel popup via ``show_address_book(parent)``.
"""

# -------------------------------------------------------------------------------
# Name:         PICA GPIB Address Book GUI
# Purpose:      Standalone GPIB primary address (0-30) reference guide
# Author:       Prathamesh Deshmukh
# Created:      22/12/2026
# Version:      V: 1.0
# -------------------------------------------------------------------------------

import tkinter as tk
from tkinter import ttk
from tkinter import font as tkfont

PROGRAM_VERSION = "1.0.0"

# -------------------------------------------------------------------------------
# --- ADDRESS BOOK ---
# -------------------------------------------------------------------------------
# One row per GPIB primary address 0-30.
# Hints, not facts: any address can be changed from an instrument's front panel,
# so modules identify instruments by their *IDN? reply and only use the address
# as a pre-selection. Always trust the scan over this table.
ADDRESS_BOOK_SEEN = "21 Oct 2026"

# (address, status, instrument, bus, last seen, note)
# status is one of: "In use", "Reserved", "Free", "Avoid", "Never"
ADDRESS_BOOK = [
    (0, "Never", "", "", "", "The PC's GPIB board (bus controller)"),
    (1, "Avoid", "", "", "", "Tektronix factory default"),
    (2, "Free", "", "", "", ""),
    (3, "Free", "", "", "", ""),
    (4, "Free", "", "", "", ""),
    (5, "Avoid", "", "", "",
     "Old Alpha-AN guess, never its real address; don't use"),
    (6, "Free", "", "", "", ""),
    (7, "Reserved", "Keithley 2182", "", "not recently",
     "Kept for the 2182"),
    (8, "In use", "SRS SR830 lock-in", "GPIB1", ADDRESS_BOOK_SEEN, ""),
    (9, "Avoid", "", "", "", "Agilent 34970A factory default"),
    (10, "In use", "Novocontrol Alpha-AN", "BDS GPIB0", "22 Oct 2026",
     "BDS PC bus, not the rack. Answers *IDN? (EOI-only); never probe mid-run"),
    (11, "In use", "Tektronix AFG3022B", "GPIB1", ADDRESS_BOOK_SEEN,
     "Switched on/off at the rack"),
    (12, "In use", "Lakeshore 350", "GPIB1", ADDRESS_BOOK_SEEN,
     "Also answers on every secondary address"),
    (13, "In use", "Keithley 6221", "GPIB1", ADDRESS_BOOK_SEEN, ""),
    (14, "Avoid", "", "", "", "Keithley 6485 factory default"),
    (15, "Avoid", "", "", "",
     "Old Lakeshore address, still in two Instrument_Control scripts"),
    (16, "Avoid", "", "", "", "Keithley 2000/2010/2700 factory default"),
    (17, "In use", "Keysight E4980A / E4991B", "GPIB1", ADDRESS_BOOK_SEEN,
     "E4980A on GPIB1 (was GPIB0). E4991B on BDS GPIB0, seen 22 Oct 2026"),
    (18, "Avoid", "", "", "", "Keithley 2450 factory default"),
    (19, "In use", "Lakeshore 340", "GPIB1", ADDRESS_BOOK_SEEN,
     "Was 12 before 3 Sep 2026; answers on every secondary"),
    (20, "In use", "Keithley 197A DMM", "GPIB1", ADDRESS_BOOK_SEEN,
     "No *IDN?: replies with a reading"),
    (21, "Never", "", "", "", "Controllers and Keysight adapters"),
    (22, "Avoid", "", "", "", "Agilent 3458A/34401A factory default"),
    (23, "In use", "Cryocon 34", "GPIB1", ADDRESS_BOOK_SEEN,
     "Was 12 before 3 Sep 2026"),
    (24, "In use", "Keithley 2400", "GPIB1", ADDRESS_BOOK_SEEN, ""),
    (25, "Free", "", "", "", ""),
    (26, "Free", "", "", "", ""),
    (27, "In use", "Keithley 6517B", "GPIB1", ADDRESS_BOOK_SEEN, ""),
    (28, "Free", "", "", "", ""),
    (29, "Free", "", "", "", ""),
    (30, "Never", "", "", "", "Used by some adapters (31 is invalid)"),
]

# Free addresses in the order to hand them out, safest first.
FREE_ADDRESSES_SAFEST_FIRST = (26, 29, 25, 28, 2, 3, 4, 6)

# Address Book colours by status: (tile background, tile text, table row).
ADDRESS_BOOK_COLOURS = {
    "In use": ('#5E8C4F', '#FFFFFF', '#D9E8CF'),
    "Reserved": ('#8F8173', '#FFFFFF', '#E5DCD3'),
    "Free": ('#FFFFFF', '#2C2825', '#FFFFFF'),
    "Avoid": ('#E3B24A', '#2C2825', '#F6E3B8'),
    "Never": ('#B5483B', '#FFFFFF', '#EDC2BB'),
}

# Long instrument names shortened to fit an address tile.
_TILE_NAME_CUTS = (
    ("Keithley ", "K"), ("Lakeshore ", "LS"), ("Tektronix ", ""),
    ("SRS ", ""), (" lock-in", ""), ("Keysight ", ""),
    ("Novocontrol ", ""), (" DMM", ""),
)


def _tile_name(row):
    """Short instrument name for a tile, or the status for an empty address."""
    name = row[2]
    if not name:
        return row[1].lower()
    for old, new in _TILE_NAME_CUTS:
        name = name.replace(old, new)
    return name


class GPIBAddressBookGUI:
    """Standalone GPIB Address Book window (0-30 colour map + details table)."""

    BG = '#B8A392'
    PANEL = '#E5DCD3'
    TEXT = '#1A1A1A'
    DIM = '#4A423C'
    ACCENT = '#BA6B5E'
    FONT_BASE = ('Segoe UI', 11)

    def __init__(self, root):
        self.root = root
        self.root.title("PICA GPIB Address Book")
        self.root.configure(bg=self.BG)
        self.root.geometry("1000x860")
        self.root.minsize(820, 600)
        self._build_ui()

    def _build_ui(self):
        bg, panel, text, dim, accent = (
            self.BG, self.PANEL, self.TEXT, self.DIM, self.ACCENT
        )
        font_base = self.FONT_BASE

        frame = tk.Frame(self.root, bg=bg, padx=16, pady=12)
        frame.pack(fill='both', expand=True)
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(4, weight=1)

        # --- headline --------------------------------------------------------
        head = tk.Frame(frame, bg=bg)
        head.grid(row=0, column=0, sticky='ew')
        tk.Label(head, text="GPIB Address Book", bg=bg, fg=accent,
                 font=('Segoe UI', 18, 'bold')).pack(side='left')
        tk.Label(head, text=f"  bus as seen {ADDRESS_BOOK_SEEN} · hints, trust the scan",
                 bg=bg, fg=dim, font=('Segoe UI', 10)).pack(side='left', pady=(8, 0))
        tk.Label(head, text=f"Next free address:  {FREE_ADDRESSES_SAFEST_FIRST[0]}",
                 bg=ADDRESS_BOOK_COLOURS["In use"][0], fg='#FFFFFF',
                 font=('Segoe UI', 13, 'bold'), padx=12, pady=4).pack(side='right')

        # --- legend with counts ----------------------------------------------
        legend = tk.Frame(frame, bg=bg)
        legend.grid(row=1, column=0, sticky='w', pady=(8, 6))
        for status, (tile_bg, tile_fg, _) in ADDRESS_BOOK_COLOURS.items():
            count = sum(1 for row in ADDRESS_BOOK if row[1] == status)
            tk.Label(legend, text=f" {status}  {count} ", bg=tile_bg, fg=tile_fg,
                     font=('Segoe UI', 10, 'bold'), padx=6, pady=2,
                     highlightthickness=1, highlightbackground='#8F8173',
                     highlightcolor='#8F8173').pack(side='left', padx=(0, 8))

        # --- address map: 0-30 in rows of eight -------------------------------
        grid = tk.Frame(frame, bg=bg)
        grid.grid(row=2, column=0, sticky='ew')
        cols = 8
        for c in range(cols):
            grid.columnconfigure(c, weight=1, uniform='tile')
        tiles = list(ADDRESS_BOOK) + [(31, "Never", "", "", "", "Invalid address")]
        tree_rows = {}

        def _select(addr):
            item = tree_rows.get(addr)
            if item:
                tree.selection_set(item)
                tree.see(item)

        for i, row in enumerate(tiles):
            tile_bg, tile_fg, _ = ADDRESS_BOOK_COLOURS[row[1]]
            tile = tk.Frame(grid, bg=tile_bg, highlightthickness=1,
                            highlightbackground='#8F8173', highlightcolor='#8F8173',
                            padx=6, pady=4, cursor='hand2')
            tile.grid(row=i // cols, column=i % cols, sticky='nsew', padx=3, pady=3)
            num = tk.Label(tile, text=str(row[0]), bg=tile_bg, fg=tile_fg,
                           font=('Segoe UI', 18, 'bold'))
            num.pack(anchor='w')
            name = tk.Label(tile, text=_tile_name(row) if row[0] < 31 else "invalid",
                            bg=tile_bg, fg=tile_fg,
                            font=('Segoe UI', 10, 'bold' if row[2] else 'normal'))
            name.pack(anchor='w')
            for widget in (tile, num, name):
                widget.bind('<Button-1>', lambda _e, a=row[0]: _select(a))

        # --- full table --------------------------------------------------------
        tk.Label(frame, text="DETAILS  (click a tile to jump to its row)", bg=bg, fg=dim,
                 font=('Segoe UI', 10, 'bold')).grid(row=3, column=0, sticky='w',
                                                     pady=(12, 4))
        table = tk.Frame(frame, bg=bg)
        table.grid(row=4, column=0, sticky='nsew')
        table.rowconfigure(0, weight=1)
        table.columnconfigure(0, weight=1)

        style = ttk.Style(self.root)
        line = tkfont.Font(root=self.root, font=font_base).metrics('linespace')
        style.configure('AddrBook.Treeview', font=font_base, rowheight=int(line * 1.4))
        style.configure('AddrBook.Treeview.Heading', font=font_base + ('bold',))

        columns = ("addr", "status", "instrument", "bus", "seen", "note")
        headings = ("Addr", "Status", "Instrument", "Bus", "Last seen", "Note")
        widths = (55, 90, 220, 65, 115, 340)
        tree = ttk.Treeview(table, columns=columns, show='headings',
                            style='AddrBook.Treeview')
        for col, heading, width in zip(columns, headings, widths):
            tree.heading(col, text=heading)
            tree.column(col, width=width, minwidth=width,
                        anchor='center' if col in ("addr", "status", "bus") else 'w',
                        stretch=(col == "note"))
        for status, (_, _, row_bg) in ADDRESS_BOOK_COLOURS.items():
            tree.tag_configure(status, background=row_bg)
        for row in ADDRESS_BOOK:
            tree_rows[row[0]] = tree.insert('', 'end', values=row, tags=(row[1],))
        scroll = ttk.Scrollbar(table, orient='vertical', command=tree.yview)
        tree.configure(yscrollcommand=scroll.set)
        tree.grid(row=0, column=0, sticky='nsew')
        scroll.grid(row=0, column=1, sticky='ns')
        self.tree = tree

        notes = ("•  Lakeshores also answer on every secondary address "
                 "(GPIB1::12::0 to ::12::30): same instrument, not more of them.\n"
                 "•  GPIB0 entries failing with VI_ERROR_ALLOC are stale; a "
                 "VI_ERROR_TMO is a busy instrument, not a free address.\n"
                 "•  New address: set it on the front panel, edit ADDRESS_BOOK in "
                 "GPIB_Address_Book_GUI.py, GPIB_Instrument_Scanner_GUI.py and "
                 "VISA_Instrument_Scanner_GUI.py, and update the module's *_ADDRESS_HINT.")
        tk.Label(frame, text=notes, justify='left', anchor='w', wraplength=950,
                 bg=bg, fg=text, font=('Segoe UI', 10)).grid(
            row=5, column=0, sticky='ew', pady=(10, 0))

        tk.Button(frame, text="Close", command=self.root.destroy, bg=panel, fg=accent,
                  font=font_base, relief='flat', pady=6).grid(
            row=6, column=0, sticky='ew', pady=(10, 0))


def show_address_book(parent):
    """Open the Address Book popup over parent and return its Toplevel."""
    win = tk.Toplevel(parent)
    GPIBAddressBookGUI(win)
    return win


def main():
    root = tk.Tk()
    GPIBAddressBookGUI(root)
    root.mainloop()


if __name__ == "__main__":
    main()
