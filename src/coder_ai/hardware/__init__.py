"""Read-only hardware detection and system profiling for CODER AI."""

from coder_ai.hardware.detector import detect_hardware
from coder_ai.hardware.models import HardwareProfile

__all__ = ["HardwareProfile", "detect_hardware"]
