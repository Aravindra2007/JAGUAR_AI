


import tkinter as tk
from threading import Thread, current_thread, main_thread
from PIL import Image, ImageTk, ImageDraw
import os
import queue


class JaguarOverlay:

    def __init__(self, start_callback=None, stop_callback=None):
        self.root = None

        # UI
        self.frame = None
        self.canvas = None
        self.status_label = None
        self.logo_img = None

        # Animation
        self.ring = None
        self.ring_radius = 40
        self.pulse_direction = 1
        self.is_listening = False

        # State
        self.status = "Idle"
        self.expanded = False
        self.running = False

        # Drag
        self.offset_x = 0
        self.offset_y = 0

        # Thread-safe UI updates
        self.update_queue = queue.Queue()

        # Destroyed flag for safe shutdown from background threads
        self._destroyed = False

        # Callbacks
        self.start_callback = start_callback
        self.stop_callback = stop_callback

        # Status colors
        self.status_colors = {
            "Idle": "#263238",
            "Listening...": "#087f5b",
            "Processing...": "#b85c00",
            "Awaiting confirmation...": "#a47f00",
            "Offline": "#9b2c2c",
        }

    # ==========================================================
    # CREATE CIRCULAR IMAGE
    # ==========================================================

    def create_circle_image(self, path, size=(76, 76)):

        img = Image.open(path).convert("RGBA")
        img = img.resize(size, Image.Resampling.LANCZOS)

        mask = Image.new("L", size, 0)

        draw = ImageDraw.Draw(mask)
        draw.ellipse(
            (0, 0, size[0] - 1, size[1] - 1),
            fill=255
        )

        img.putalpha(mask)

        return ImageTk.PhotoImage(img)

    # ==========================================================
    # CREATE OVERLAY
    # ==========================================================

    def create_overlay(self):

        self.root = tk.Tk()

        # Remove title bar
        self.root.overrideredirect(True)
        self.root.bind("<Map>", self.restore_window)

        # Always on top
        self.root.attributes("-topmost", True)

        # Transparency
        self.root.attributes("-alpha", 0.96)

        # Initial size
        self.set_window_size()

        # Background
        self.root.configure(bg="#101820")

        # Main frame
        self.frame = tk.Frame(
            self.root,
            bg="#101820"
        )

        self.frame.pack(
            fill="both",
            expand=True
        )

        # Build square UI
        self.build_square_ui()

        # Mouse controls
        self.root.bind(
            "<Button-1>",
            self.start_drag
        )

        self.root.bind(
            "<B1-Motion>",
            self.do_drag
        )

        self.root.bind(
            "<ButtonRelease-1>",
            self.on_click
        )

        # Right click = close
        self.root.bind(
            "<Button-3>",
            self.close_app
        )

        # Process external status updates
        self.process_queue()

    # ==========================================================
    # WINDOW SIZE
    # ==========================================================

    def set_window_size(self):

        if self.expanded:

            width = 500
            height = 100

        else:

            width = 210
            height = 225

        screen_width = self.root.winfo_screenwidth()

        # Keep current position if possible
        try:
            x = self.root.winfo_x()
            y = self.root.winfo_y()

            if x <= 0:
                x = screen_width - width - 30

        except Exception:

            x = screen_width - width - 30
            y = 80

        self.root.geometry(
            f"{width}x{height}+{x}+{y}"
        )

    # ==========================================================
    # SQUARE UI
    # ==========================================================

    def build_square_ui(self):
        self.clear_frame()

        # --- Top Control Bar (Close & Minimize) ---
        ctrl_bar = tk.Frame(self.frame, bg="#101820")
        ctrl_bar.pack(fill="x", pady=(0, 0))

        close_btn = tk.Button(
            ctrl_bar,
            text="✕",
            command=self.close_app,
            font=("Segoe UI", 10, "bold"),
            fg="#78909c",
            bg="#101820",
            relief="flat",
            bd=0,
            cursor="hand2",
            activeforeground="white",
            activebackground="#9b2c2c"
        )
        close_btn.pack(side="right", padx=5)

        min_btn = tk.Button(
            ctrl_bar,
            text="−",
            command=self.minimize_app,
            font=("Segoe UI", 10, "bold"),
            fg="#78909c",
            bg="#101820",
            relief="flat",
            bd=0,
            cursor="hand2",
            activeforeground="white",
            activebackground="#263238"
        )
        min_btn.pack(side="right", padx=5)

        self.canvas = tk.Canvas(
            self.frame,
            width=130,
            height=130,
            bg="#101820",
            highlightthickness=0
        )

        self.canvas.pack(
            pady=(8, 0)
        )

        # ------------------------------------------------------
        # LOGO
        # ------------------------------------------------------

        logo_path = "static/icon.png"

        if os.path.exists(logo_path):
            self.logo_img = self.create_circle_image(
                logo_path,
                (76, 76)
            )
            self.canvas.create_image(
                65,
                65,
                image=self.logo_img
            )

        else:

            self.canvas.create_text(
                65,
                65,
                text="🐆",
                font=("Segoe UI", 32),
                fill="#20e6d7"
            )

        # ------------------------------------------------------
        # GLOW RING
        # ------------------------------------------------------

        self.ring = self.canvas.create_oval(
            25,
            25,
            105,
            105,
            outline="#20e6d7",
            width=2,
            state="hidden"
        )

        # ------------------------------------------------------
        # TITLE
        # ------------------------------------------------------

        title = tk.Label(
            self.frame,
            text="JAGUAR AI",
            font=("Segoe UI", 11, "bold"),
            fg="#20e6d7",
            bg="#101820"
        )

        title.pack(
            pady=(0, 7)
        )

        # ------------------------------------------------------
        # STATUS
        # ------------------------------------------------------

        self.status_label = tk.Label(
            self.frame,
            text=f"● {self.status}",
            font=("Segoe UI", 9, "bold"),
            fg="white",
            bg=self.status_colors.get(
                self.status,
                "#263238"
            ),
            padx=15,
            pady=5
        )

        self.status_label.pack()

        # ------------------------------------------------------
        # HINT
        # ------------------------------------------------------

        hint = tk.Label(
            self.frame,
            text="Click to control",
            font=("Segoe UI", 7),
            fg="#78909c",
            bg="#101820"
        )

        hint.pack(
            pady=(6, 0)
        )

        # Restore listening animation
        if self.is_listening:

            self.canvas.itemconfig(
                self.ring,
                state="normal"
            )

            self.animate_ring()

    # ==========================================================
    # EXPANDED CONTROL BAR
    # ==========================================================

    def build_control_bar(self):

        self.clear_frame()

        self.root.configure(
            bg="#101820"
        )

        # ------------------------------------------------------
        # LEFT LOGO
        # ------------------------------------------------------

        logo_frame = tk.Frame(
            self.frame,
            bg="#101820"
        )

        logo_frame.pack(
            side="left",
            padx=(12, 8)
        )

        logo_path = "static/icon.png"

        if os.path.exists(logo_path):

            self.logo_img = self.create_circle_image(
                logo_path,
                (60, 60)
            )

            logo = tk.Label(
                logo_frame,
                image=self.logo_img,
                bg="#101820"
            )

        else:

            logo = tk.Label(
                logo_frame,
                text="🐆",
                font=("Segoe UI", 28),
                fg="#20e6d7",
                bg="#101820"
            )

        logo.pack()

        # ------------------------------------------------------
        # JAGUAR INFO
        # ------------------------------------------------------

        info = tk.Frame(
            self.frame,
            bg="#101820"
        )

        info.pack(
            side="left",
            padx=5
        )

        tk.Label(
            info,
            text="JAGUAR AI",
            font=("Segoe UI", 11, "bold"),
            fg="#20e6d7",
            bg="#101820"
        ).pack(
            anchor="w"
        )

        self.status_label = tk.Label(
            info,
            text=f"● {self.status}",
            font=("Segoe UI", 8, "bold"),
            fg="white",
            bg=self.status_colors.get(
                self.status,
                "#263238"
            ),
            padx=10,
            pady=4
        )

        self.status_label.pack(
            anchor="w",
            pady=(5, 0)
        )

        # ------------------------------------------------------
        # CONTROL BUTTONS
        # ------------------------------------------------------

        controls = tk.Frame(
            self.frame,
            bg="#101820"
        )

        controls.pack(
            side="left",
            padx=15
        )

        # START
        self.start_button = tk.Button(
            controls,
            text="▶  START",
            command=self.start_jaguar,
            font=("Segoe UI", 9, "bold"),
            fg="white",
            bg="#087f5b",
            activebackground="#099268",
            activeforeground="white",
            relief="flat",
            bd=0,
            padx=14,
            pady=7,
            cursor="hand2"
        )

        self.start_button.grid(
            row=0,
            column=0,
            padx=4
        )

        # STOP
        self.stop_button = tk.Button(
            controls,
            text="■  STOP",
            command=self.stop_jaguar,
            font=("Segoe UI", 9, "bold"),
            fg="white",
            bg="#9b2c2c",
            activebackground="#c0392b",
            activeforeground="white",
            relief="flat",
            bd=0,
            padx=14,
            pady=7,
            cursor="hand2"
        )

        self.stop_button.grid(
            row=0,
            column=1,
            padx=4
        )

        # COLLAPSE
        self.collapse_button = tk.Button(
            controls,
            text="−",
            command=self.minimize_app,
            font=("Segoe UI", 13, "bold"),
            fg="#20e6d7",
            bg="#18242c",
            activebackground="#22333d",
            activeforeground="#20e6d7",
            relief="flat",
            bd=0,
            width=3,
            cursor="hand2"
        )

        self.collapse_button.grid(
            row=0,
            column=2,
            padx=(8, 0)
        )

        # close button
        self.close_button = tk.Button(
            controls,
            text="✕",
            command=self.close_app,
            font=("Segoe UI", 13, "bold"),
            fg="#78909c",
            bg="#18242c",
            activebackground="#22333d",
            activeforeground="#9b2c2c",
            relief="flat",
            bd=0,
            width=3,
            cursor="hand2" 
        )
        self.close_button.grid(
            row=0,
            column=3,
            padx=(4, 0)
        )

    # ==========================================================
    # RESTORE WINDOW
    # ==========================================================

    def restore_window(self, event=None):
        if self.root and self.root.state() == "normal":
            self.root.after_idle(
                lambda: self.root.overrideredirect(True)
            )

    # ==========================================================
    # CLEAR FRAME
    # ==========================================================

    def clear_frame(self):

        for widget in self.frame.winfo_children():
            widget.destroy()

        self.canvas = None
        self.status_label = None
        self.ring = None

    # ==========================================================
    # EXPAND
    # ==========================================================

    def expand(self):

        if self.expanded:
            return

        self.expanded = True

        self.set_window_size()

        self.build_control_bar()

    # ==========================================================
    # COLLAPSE
    # ==========================================================

    def collapse(self):

        if not self.expanded:
            return

        self.expanded = False

        self.set_window_size()

        self.build_square_ui()

    # ==========================================================
    # START JAGUAR
    # ==========================================================

    def start_jaguar(self):

        if self.running:
            return

        self.running = True

        self.update_status_internal(
            "Listening..."
        )

        print("Jaguar AI STARTED")

        # Call your real Jaguar start function
        if self.start_callback:

            try:
                self.start_callback()

            except Exception as e:

                print(
                    "Start callback error:",
                    e
                )

    # ==========================================================
    # STOP JAGUAR
    # ==========================================================

    def stop_jaguar(self):

        if not self.running:
            return

        self.running = False

        self.update_status_internal(
            "Idle"
        )

        print("Jaguar AI STOPPED")

        # Call your real Jaguar stop function
        if self.stop_callback:

            try:
                self.stop_callback()

            except Exception as e:

                print(
                    "Stop callback error:",
                    e
                )

    # ==========================================================
    # STATUS UPDATE
    # ==========================================================

    def update_status_internal(self, status):

        if self._destroyed:
            return

        self.status = status

        if not self.status_label:
            return

        color = self.status_colors.get(
            status,
            "#263238"
        )

        self.status_label.config(
            text=f"● {status}",
            bg=color
        )

        # Listening animation
        if status == "Listening...":

            self.is_listening = True

            if self.canvas and self.ring:

                self.canvas.itemconfig(
                    self.ring,
                    state="normal"
                )

                self.animate_ring()

        else:

            self.is_listening = False

            if self.canvas and self.ring:

                self.canvas.itemconfig(
                    self.ring,
                    state="hidden"
                )

    # ==========================================================
    # PUBLIC STATUS UPDATE
    # ==========================================================

    def update_status(self, status):

        # Put update into queue
        self.update_queue.put(
            ("status", status)
        )

    # ==========================================================
    # QUEUE PROCESSOR
    # ==========================================================

    def process_queue(self):

        if self._destroyed:
            return

        try:

            while True:

                action, value = (
                    self.update_queue.get_nowait()
                )

                if action == "status":
                    self.update_status_internal(value)

                elif action == "show":
                    self.show_overlay()

                elif action == "hide":
                    self.root.withdraw()

        except queue.Empty:
            pass

        if self.root and not self._destroyed:

            self.root.after(
                50,
                self.process_queue
            )

    # ==========================================================
    # GLOWING RING
    # ==========================================================

    def animate_ring(self):

        if not self.is_listening:
            return

        if not self.canvas or not self.ring:
            return

        self.ring_radius += (
            self.pulse_direction * 1.5
        )

        if self.ring_radius >= 50:

            self.ring_radius = 50
            self.pulse_direction = -1

        elif self.ring_radius <= 36:

            self.ring_radius = 36
            self.pulse_direction = 1

        center = 65

        x0 = center - self.ring_radius
        y0 = center - self.ring_radius
        x1 = center + self.ring_radius
        y1 = center + self.ring_radius

        self.canvas.coords(
            self.ring,
            x0,
            y0,
            x1,
            y1
        )

        self.canvas.itemconfig(
            self.ring,
            outline="#20e6d7"
        )

        self.root.after(
            45,
            self.animate_ring
        )

    # ==========================================================
    # DRAG
    # ==========================================================

    def start_drag(self, event):

        self.offset_x = event.x
        self.offset_y = event.y

        self.drag_start_x = event.x_root
        self.drag_start_y = event.y_root

    def do_drag(self, event):

        x = (
            self.root.winfo_x()
            + event.x_root
            - self.drag_start_x
        )

        y = (
            self.root.winfo_y()
            + event.y_root
            - self.drag_start_y
        )

        self.root.geometry(
            f"+{x}+{y}"
        )

        self.drag_start_x = event.x_root
        self.drag_start_y = event.y_root

    # ==========================================================
    # CLICK
    # ==========================================================

    def on_click(self, event):

        # Don't expand when clicking buttons
        widget = event.widget

        if isinstance(widget, tk.Button):
            return

        if not self.expanded:

            self.expand()

    # ==========================================================
    # CLOSE
    # ==========================================================

    def close_app(self, event=None):
        self._destroyed = True
        if self.root:
            self.root.withdraw()

    # ==========================================================
    # MINIMIZE
    # ==========================================================

    def minimize_app(self):
        if self.root:
            self.root.overrideredirect(False)
            self.root.iconify()

    # ==========================================================
    # RUN
    # ==========================================================

    def run(self):
        self.create_overlay()
        self.root.mainloop()


    # ==========================================================
    # SHOW OVERLAY
    # ==========================================================
    def show_overlay(self):
        if self.root:
            self.root.deiconify()
            self.root.lift()
            self.root.attributes("-topmost", True)


# ==============================================================
# YOUR JAGUAR FUNCTIONS
# ==============================================================

def start_jaguar_voice():
    import state
    listener = state.get_listener()
    if listener:
        print(">>> Overlay: Requesting Voice system start...")
        listener.start_listening()
    else:
        print(">>> Overlay Error: Listener not found in state")

def stop_jaguar_voice():
    import state
    listener = state.get_listener()
    if listener:
        print(">>> Overlay: Requesting Voice system stop...")
        listener.stop_listening()
    else:
        print(">>> Overlay Error: Listener not found in state")


# ==============================================================
# CREATE OVERLAY INSTANCE (Optional - for status updates)
# ==============================================================
overlay_instance = JaguarOverlay(
    start_callback=start_jaguar_voice,
    stop_callback=stop_jaguar_voice
)


# ==============================================================
# START OVERLAY
# ==============================================================

import threading

_main_thread_id = main_thread().ident


def start_overlay():
    if current_thread().ident != _main_thread_id:
        raise RuntimeError(
            "Overlay must be started from the main thread (Tkinter requirement)."
        )
    if overlay_instance.root is None:
        overlay_instance.run()
    else:
        overlay_instance.show_overlay()



# ==============================================================
# UPDATE OVERLAY FROM JAGUAR
# ==============================================================


def update_overlay(status):
    if overlay_instance._destroyed:
        return
    overlay_instance.update_status(status)


# ==============================================================
# TEST
# ==============================================================

if __name__ == "__main__":

    start_overlay()

    import time

    time.sleep(2)

    update_overlay(
        "Idle"
    )
