"""Destination-only Part caption reader. No file downloads."""
import re
from .destination_inventory import validate_keys

_PART=re.compile(r"^[ \t]*Part[ \t]*:[ \t]*(.*)$",re.I|re.M)

class CaptionProblem(ValueError):
    """Constant diagnostic code, not remote text."""

class CaptionInventoryVerifier:
    def __init__(self,destination):
        self.destination=destination

    async def __call__(self,message):
        if getattr(message,"chat_id",None)!=self.destination:
            raise CaptionProblem("CAPTION_WRONG_CHAT")
        name=getattr(getattr(message,"file",None),"name",None)
        if not isinstance(name,str) or not name.lower().endswith(".edz"):
            raise CaptionProblem("CAPTION_NOT_EDZ")
        raw=getattr(message,"raw_text",None)
        if not isinstance(raw,str):
            raise CaptionProblem("CAPTION_MISSING")
        parts=[p.strip() for p in _PART.findall(raw)]
        if len(parts)!=1 or parts[0].casefold() in ("","unknown","n/a","none","null","multi-part"):
            raise CaptionProblem("CAPTION_PART_MISSING_OR_AMBIGUOUS")
        key=parts[0]
        if len(key)>512 or any(c in key for c in (",",";","\n","\r")):
            raise CaptionProblem("CAPTION_PART_AMBIGUOUS")
        return validate_keys((key,))
