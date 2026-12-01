"""Destination-only Part caption reader. No file downloads."""
import re
from .destination_inventory import validate_keys

_PART=re.compile(r"^[ \t]*Part[ \t]*:[ \t]*(.*)$",re.I|re.M)

class CaptionInventoryVerifier:
    def __init__(self,destination):
        self.destination=destination

    async def __call__(self,message):
        if getattr(message,"chat_id",None)!=self.destination:
            raise ValueError("Wrong destination message")
        name=getattr(getattr(message,"file",None),"name",None)
        if not isinstance(name,str) or not name.lower().endswith(".edz"):
            raise ValueError("Not an EDZ")
        raw=getattr(message,"raw_text",None)
        if not isinstance(raw,str):
            raise ValueError("Missing caption")
        parts=[p.strip() for p in _PART.findall(raw)]
        if len(parts)!=1 or parts[0].casefold() in ("","unknown","n/a","none","null","multi-part"):
            raise ValueError("Missing or ambiguous Part caption")
        key=parts[0]
        if len(key)>512 or any(c in key for c in (",",";","\n","\r")):
            raise ValueError("Ambiguous Part caption")
        return validate_keys((key,))
