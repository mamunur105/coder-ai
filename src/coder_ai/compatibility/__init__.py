"""Read-only hardware-based model compatibility assessment and recommendation."""

from coder_ai.compatibility.assess import assess_model
from coder_ai.compatibility.recommend import evaluate, recommend
from coder_ai.compatibility.schema import Assessment, CompatibilityReport, Recommendation

__all__ = ["Assessment", "CompatibilityReport", "Recommendation", "assess_model",
           "evaluate", "recommend"]
