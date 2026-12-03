"""Show JAS application progress using the standalone runner's dashboard."""
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "local-browser-automation"))

import live_view
from live_view import LiveWindow, show_live


def send(command):
    print(json.dumps(command), flush=True)


def follow_application(live):
    # The main GUI continues to handle pause/resume locally. Forward control
    # changes from that window to the application runner as they happen.
    send("ready")
    for line in sys.stdin:
        kind, *details = json.loads(line)
        if kind == "frame":
            live.frames.append(details[0])
        elif kind == "finished":
            live.emit(kind, *details)
            return
        else:
            live.emit(kind, *details)
    live.emit("finished", 1, "Run ended", "The application runner disconnected.")


# Tk button handlers run on the main thread. Mirror the resulting commands
# to JAS, which owns the browser context and its application checkpoints.
class ApplicationWindow(LiveWindow):
    def handle_event(self, kind, *details):
        if kind == "finishing_checks" and self.state != "stopping":
            self.set_state("finishing_checks")
            self.step_status.set(details[0])
            self.message.set("The runner is finishing its application checks.")
        super().handle_event(kind, *details)

    def toggle_pause(self):
        was_paused = self.state == "paused"
        super().toggle_pause()
        send("resume" if was_paused else "pause")

    def close(self):
        was_active = self.state not in {"finished", "stopping"}
        super().close()
        if was_active:
            send("stop")


if __name__ == "__main__":
    live_view.LiveWindow = ApplicationWindow
    sys.exit(show_live(follow_application, "JAS · Job application"))
