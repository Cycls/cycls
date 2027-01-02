"""Speech to text for Cycls agents. The Transcribe tool (tool.py, run.py) is heard by a deployed function
(examples/functions/transcribe.py). The microphone is heard by ElevenLabs Scribe or the shared cycls-transcribe
service on Modal GPUs (client.py, elevenlabs.py). See docs/notes/transcribe.md."""
from .client import (Busy, OverAllowance, Refused, Unavailable, configured, engine, fallback, hear_short,
                     service_configured, short, subject_of, warm)

__all__ = ["Busy", "OverAllowance", "Refused", "Unavailable", "configured", "engine", "fallback", "hear_short",
           "service_configured", "short", "subject_of", "warm"]
