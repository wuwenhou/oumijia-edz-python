"""Destination-only Part caption reader. No file downloads."""
import re
from .destination_inventory import validate_keys
from .filename_inventory_v2 import file_key, is_file_key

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
        if "Mode: original-edz" in raw.splitlines():
            files=re.findall(r"^File:[ \t]*([^\r\n]+)$",raw,re.M)
            hashes=re.findall(r"^SHA-256:[ \t]*([a-f0-9]{64})[ \t]*$",raw,re.M)
            if len(files)!=1 or files[0].strip()!=name or len(hashes)!=1:
                raise CaptionProblem("ORIGINAL_EDZ_CAPTION_MISMATCH")
            return (file_key(name),)
        parts=[p.strip() for p in _PART.findall(raw)]
        if len(parts)!=1 or parts[0].casefold() in ("","unknown","n/a","none","null","multi-part"):
            raise CaptionProblem("CAPTION_PART_MISSING_OR_AMBIGUOUS")
        key=parts[0]
        if is_file_key(key):
            raise CaptionProblem("RESERVED_PART_KEY")
        if len(key)>512 or any(ord(c)<32 or ord(c)==127 for c in key):
            raise CaptionProblem("CAPTION_PART_AMBIGUOUS")
        if any(c in key for c in (",",";")):
            # The legacy single-Part publisher writes the exact Part key, not a
            # CSV list. Only accept punctuation literally for recognizable
            # single-Part captions with matching File and SHA fields.
            lines=raw.splitlines()
            files=re.findall(r"^File:[ \t]*([^\r\n]+)$",raw,re.M)
            hashes=re.findall(r"^SHA-256:[ \t]*([a-fA-F0-9]{64})[ \t]*$",raw,re.M)
            legacy=bool(lines and lines[0].startswith("EPLAN EDZ | "))
            current=bool(lines and lines[0]=="EPLAN EDZ" and re.search(r"^Request: [a-f0-9]{32}$",raw,re.M))
            if not ((legacy or current) and len(files)==1 and files[0].strip()==name and len(hashes)==1):
                raise CaptionProblem("CAPTION_PART_AMBIGUOUS")
        return validate_keys((key,))
