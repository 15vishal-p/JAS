"""Live Chromium preview and step controls for the local workflow runner."""
from __future__ import annotations

from collections import deque
from queue import Empty, SimpleQueue
from threading import Event, Thread
import tkinter as tk
from tkinter import ttk
from typing import Callable

from playwright.sync_api import BrowserContext, CDPSession, Error, Page


PREVIEW_WIDTH = 720
PREVIEW_HEIGHT = 460
STEP_NAMES = {
    "goto": "Open page", "click": "Click", "check": "Check box",
    "fill": "Fill field", "type": "Type in field", "upload": "Upload file",
    "wait": "Wait for element", "screenshot": "Take screenshot",
    "sleep": "Wait", "pause": "Wait", "keyboard": "Use keyboard",
    "evaluate": "Run page script",
}


class LiveSession:
    def __init__(self) -> None:
        self.events = SimpleQueue()
        self.frames = deque(maxlen=1)
        self.pause = Event()
        self.stop = Event()
        self.decisions = SimpleQueue()
        self.cdp: CDPSession | None = None

    def emit(self, kind: str, *details: object) -> None:
        self.events.put((kind, *details))

    def watch(self, context: BrowserContext, page: Page) -> None:
        self.cdp = None
        try:
            cdp = context.new_cdp_session(page)

            def receive_frame(frame: dict) -> None:
                self.frames.append(frame["data"])
                try:
                    cdp.send("Page.screencastFrameAck", {"sessionId": frame["sessionId"]})
                except Error:
                    pass

            cdp.on("Page.screencastFrame", receive_frame)
            cdp.send("Page.startScreencast", {
                "format": "png", "maxWidth": PREVIEW_WIDTH, "maxHeight": PREVIEW_HEIGHT,
            })
            self.cdp = cdp
        except Error:
            self.emit("preview_unavailable")

    def capture_final_frame(self) -> None:
        if self.cdp is None:
            return
        try:
            viewport = self.cdp.send("Page.getLayoutMetrics")["cssLayoutViewport"]
            width, height = viewport["clientWidth"], viewport["clientHeight"]
            if width > 0 and height > 0:
                frame = self.cdp.send("Page.captureScreenshot", {
                    "format": "png",
                    "clip": {
                        "x": viewport["pageX"], "y": viewport["pageY"],
                        "width": width, "height": height,
                        "scale": min(1, PREVIEW_WIDTH / width, PREVIEW_HEIGHT / height),
                    },
                })
                self.frames.append(frame["data"])
        except Error:
            pass

    def check_stop(self) -> None:
        if self.stop.is_set():
            raise InterruptedError("Stopped from the live view")

    def wait_for_browser_input(self, page: Page) -> None:
        # Dispatch Playwright events while the user works in the browser.
        if page.is_closed():
            raise RuntimeError("The browser was closed during intervention")
        page.wait_for_timeout(100)

    def checkpoint(self, page: Page, index: int) -> None:
        self.check_stop()
        if not self.pause.is_set():
            return
        self.emit("paused", index)
        while self.pause.is_set():
            self.check_stop()
            self.wait_for_browser_input(page)
        self.check_stop()
        self.emit("resumed")

    def wait_for_intervention(self, page: Page, index: int, error_type: str) -> str:
        self.pause.clear()
        self.check_stop()
        self.emit("intervention", index, error_type)
        while True:
            self.check_stop()
            try:
                decision = self.decisions.get_nowait()
            except Empty:
                self.wait_for_browser_input(page)
            else:
                self.emit("resumed")
                return decision


class LiveWindow:
    def __init__(self, root: tk.Tk, live: LiveSession, title: str) -> None:
        self.root = root
        self.live = live
        self.state = "running"
        self.result = 1
        self.total = 0
        self.workflow_count = 0
        self.image = None

        root.title("Browser Automation")
        root.geometry("1190x730")
        root.minsize(1120, 690)
        root.configure(background="#eef2f6")
        root.columnconfigure(0, weight=1)
        root.rowconfigure(1, weight=1)
        root.protocol("WM_DELETE_WINDOW", self.close)

        style = ttk.Style(root)
        style.theme_use("clam")
        style.configure("TButton", font=("Segoe UI", 10), padding=(12, 8))
        style.configure("Treeview", font=("Segoe UI", 10), rowheight=34,
                        background="#ffffff", fieldbackground="#ffffff", foreground="#172b3c")
        style.configure("Treeview.Heading", font=("Segoe UI", 10, "bold"), padding=(6, 8))
        style.map("Treeview", background=[("selected", "#dceafa")],
                  foreground=[("selected", "#124a80")])

        header = tk.Frame(root, background="#122438", padx=24, pady=15)
        header.grid(row=0, column=0, sticky="ew")
        self.label(header, "Browser Automation", "#122438", "#ffffff", 20, True).pack(anchor="w")
        self.label(header, title, "#122438", "#bdd0e2", 10).pack(anchor="w", pady=(3, 0))

        main = tk.Frame(root, background="#eef2f6", padx=20, pady=18)
        main.grid(row=1, column=0, sticky="nsew")
        main.columnconfigure(0, weight=1, minsize=PREVIEW_WIDTH + 12)
        main.columnconfigure(1, minsize=320)
        main.rowconfigure(0, weight=1)

        preview = tk.Frame(main, background="#ffffff")
        preview.grid(row=0, column=0, sticky="nsew", padx=(0, 14))
        self.label(preview, "Browser preview", "#ffffff", "#172b3c", 12, True).pack(
            anchor="w", padx=12, pady=10)
        self.preview = tk.Label(preview, text="Waiting for the browser…", bg="#182b3e",
                                fg="#ecf3fa", font=("Segoe UI", 11))
        self.preview.pack(fill="both", expand=True)

        sidebar = tk.Frame(main, background="#ffffff", padx=12, pady=10)
        sidebar.grid(row=0, column=1, sticky="nsew")
        sidebar.columnconfigure(0, weight=1)
        sidebar.rowconfigure(3, weight=1)
        self.label(sidebar, "Workflow steps", "#ffffff", "#172b3c", 12, True).grid(row=0, sticky="w")
        self.step_status = tk.StringVar(value="Starting browser…")
        self.label(sidebar, self.step_status, "#ffffff", "#124a80", 10, True).grid(
            row=1, sticky="w", pady=(7, 4))
        self.progress = ttk.Progressbar(sidebar, mode="determinate")
        self.progress.grid(row=2, sticky="ew", pady=(0, 10))
        self.steps = ttk.Treeview(sidebar, columns=("step", "status"), show="headings",
                                  selectmode="none")
        self.steps.heading("step", text="Step", anchor="w")
        self.steps.heading("status", text="Status", anchor="w")
        self.steps.column("step", width=176, minwidth=130)
        self.steps.column("status", width=104, minwidth=100, stretch=False)
        self.steps.tag_configure("Running", background="#e4effb", foreground="#124a80")
        self.steps.tag_configure("Needs attention", background="#fff1d8", foreground="#743b04")
        self.steps.tag_configure("Done", foreground="#206044")
        self.steps.tag_configure("Done manually", foreground="#206044")
        self.steps.grid(row=3, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(sidebar, orient="vertical", command=self.steps.yview)
        scroll.grid(row=3, column=1, sticky="ns")
        self.steps.configure(yscrollcommand=scroll.set)

        footer = tk.Frame(root, bg="#ffffff", padx=20, pady=12)
        footer.grid(row=2, column=0, sticky="ew")
        footer.columnconfigure(0, weight=1)
        self.message = tk.StringVar(value="Pause the run before editing in the browser window.")
        message = self.label(footer, self.message, "#ffffff", "#263e53", 10)
        message.configure(wraplength=540, justify="left")
        message.grid(row=0, column=0, sticky="w", padx=(0, 12))
        self.pause_button = ttk.Button(footer, text="Pause", command=self.toggle_pause)
        self.pause_button.grid(row=0, column=1, padx=4)
        self.retry_button = ttk.Button(footer, text="Retry step", command=lambda: self.decide("retry"))
        self.retry_button.grid(row=0, column=2, padx=4)
        self.done_button = ttk.Button(footer, text="Mark step done",
                                      command=lambda: self.decide("manual"))
        self.done_button.grid(row=0, column=3, padx=4)
        self.close_button = ttk.Button(footer, text="End run", command=self.close)
        self.close_button.grid(row=0, column=4, padx=(4, 0))
        self.set_state("running")
        root.after(50, self.refresh)

    @staticmethod
    def label(parent, text, bg, fg, size, bold=False):
        options = {"textvariable": text} if isinstance(text, tk.StringVar) else {"text": text}
        return tk.Label(parent, **options, background=bg, foreground=fg,
                        font=("Segoe UI", size, "bold" if bold else "normal"))

    def set_state(self, state: str) -> None:
        self.state = state
        self.pause_button.configure(text="Resume" if state == "paused" else "Pause")
        self.pause_button.state(["!disabled" if state in {"running", "paused"} else "disabled"])
        for button in (self.retry_button, self.done_button):
            if state == "intervention":
                button.grid()
            else:
                button.grid_remove()

    def toggle_pause(self) -> None:
        if self.state == "paused":
            self.live.pause.clear()
            self.set_state("resuming")
            self.message.set("Resuming workflow…")
        elif self.state == "running":
            self.live.pause.set()
            self.set_state("pausing")
            self.message.set("Pausing after the current action. Wait before editing in the browser.")

    def decide(self, decision: str) -> None:
        self.set_state("resuming")
        self.message.set("Resuming workflow…")
        self.live.decisions.put(decision)

    def close(self) -> None:
        if self.state == "finished":
            self.root.destroy()
        elif self.state != "stopping":
            self.live.stop.set()
            self.set_state("stopping")
            self.close_button.state(["disabled"])
            self.message.set("Ending the run when the current action returns.")

    def refresh(self) -> None:
        try:
            while True:
                self.handle_event(*self.live.events.get_nowait())
        except Empty:
            pass
        try:
            frame = self.live.frames.pop()
        except IndexError:
            pass
        else:
            try:
                self.image = tk.PhotoImage(data=frame, format="png")
                self.preview.configure(image=self.image, text="")
            except tk.TclError:
                pass
        if self.state != "finished":
            self.root.after(50, self.refresh)

    def handle_event(self, kind: str, *details) -> None:
        if kind == "workflow":
            _, steps = details
            self.workflow_count += 1
            self.total = len(steps)
            self.progress.configure(maximum=self.total, value=0)
            self.steps.delete(*self.steps.get_children())
            for index, step in enumerate(steps, start=1):
                action = step.get("action")
                label = step.get("label") or STEP_NAMES.get(action, str(action))
                self.steps.insert("", "end", iid=str(index), values=(f"{index}. {label}", "Pending"))
            self.step_status.set("Opening browser…" if self.workflow_count == 1 else "Checking saved profile…")
        elif kind == "step":
            index, status = details
            item = str(index)
            label, _ = self.steps.item(item, "values")
            self.steps.item(item, values=(label, status), tags=(status,))
            self.steps.see(item)
            if status in {"Done", "Done manually", "Skipped"}:
                self.progress.configure(value=index)
            if status == "Running" and self.state == "running":
                self.step_status.set(f"Running step {index} of {self.total}")
        elif kind == "preview_unavailable":
            self.preview.configure(text="Preview unavailable. Use the browser window.")
        elif self.state == "stopping" and kind != "finished":
            return
        elif kind == "paused":
            index, = details
            self.set_state("paused")
            self.step_status.set(f"Paused before step {index}" if index <= self.total else "Paused after final step")
            self.message.set("Make your changes in the browser window, then click Resume.")
        elif kind == "intervention":
            index, error_type = details
            self.set_state("intervention")
            self.step_status.set(f"Step {index} needs attention · {error_type}")
            self.message.set("Fix the page in the browser, then retry. If you completed the action yourself, mark it done.")
        elif kind == "resumed":
            self.set_state("running")
            self.message.set("Pause the run before editing in the browser window.")
        elif kind == "finished":
            self.result, title, message = details
            self.set_state("finished")
            self.step_status.set(title)
            self.message.set(message)
            self.close_button.configure(text="Close")
            self.close_button.state(["!disabled"])


def show_live(replay: Callable[[LiveSession], None], title: str) -> int:
    live = LiveSession()
    root = tk.Tk()
    window = LiveWindow(root, live, title)

    def worker() -> None:
        try:
            replay(live)
        except InterruptedError:
            live.emit("finished", 130, "Run stopped", "Completed actions are recorded in automation.log.")
        except Exception as error:
            live.emit("finished", 1, "Run failed",
                      f"{type(error).__name__}. Check the workflow, browser, and automation.log.")
        else:
            live.emit("finished", 0, "Run complete", "The final browser preview is available above.")

    thread = Thread(target=worker, name="workflow")
    root.after(100, thread.start)
    root.mainloop()
    thread.join()
    return window.result
