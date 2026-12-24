"""One local AI at a time on this PC. Denwright keeps the line that every tool it starts waits in: Ollama and LM Studio are asked through
it, and a tool that runs a model itself (speech, pictures, training) holds an AiTurn while it does. Without Denwright nothing waits.

A connection that says "turn" is a place in the line: a byte comes when it is our turn, and closing it ends the turn, also when this program dies."""
import os
import socket

VARIABLE = "DENWRIGHT_AI_TURN"


class AiTurn:
    """`with AiTurn(stop, say):` waits for the turn and holds it. stop(): whether to give up waiting, asked twice a second; the block runs
    all the same, so look at it there. say(text): told once, when there is something to wait for. Take the tool's own lock first."""

    def __init__(self, stop=lambda: False, say=lambda text: None):
        self.stop, self.say, self.line = stop, say, None

    def __enter__(self):
        host, _, port = os.environ.get(VARIABLE, "").rpartition(":")
        if host != "127.0.0.1" or not port.isdecimal() or not 0 < int(port) < 65536:
            return self
        try:
            self.line = socket.create_connection((host, int(port)), 5)
            self.line.sendall(b"turn\n")
            self.line.settimeout(0.5)
        except OSError:  # Denwright is closed
            self.close()
            return self
        told = False
        while not self.stop():
            try:
                self.line.recv(1)  # the byte; or nothing: Denwright was closed, and nobody waits any more
                return self
            except TimeoutError:
                if not told:
                    told = True
                    self.say("Waiting: another tool uses the AI on this PC")
            except OSError:
                break
        self.close()
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        """Ends the turn, or the waiting for it. From any thread, as often as you like."""
        if self.line:
            self.line.close()
