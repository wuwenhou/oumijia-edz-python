import asyncio
from types import SimpleNamespace as NS
import pytest
from edzbot.caption_inventory_v2 import CaptionInventoryVerifier

def test_legacy_part():
    m=NS(chat_id=-1001,file=NS(name="A.edz"),raw_text="EPLAN EDZ | Siemens\nPart: SIE.A-1\nFile: A.edz")
    assert asyncio.run(CaptionInventoryVerifier(-1001)(m))==("SIE.A-1",)

@pytest.mark.parametrize("caption",["","Part: Unknown","Part: A\nPart: B","Part: A,B"])
def test_ambiguous(caption):
    m=NS(chat_id=-1001,file=NS(name="A.edz"),raw_text=caption)
    with pytest.raises(ValueError):
        asyncio.run(CaptionInventoryVerifier(-1001)(m))

@pytest.mark.parametrize("key",["SIE.A,B","SIE.A;B"])
def test_legacy_punctuation_is_literal(key):
    caption="EPLAN EDZ | Siemens\nPart: "+key+"\nFile: A.edz\nSHA-256: "+"a"*64
    m=NS(chat_id=-1001,file=NS(name="A.edz"),raw_text=caption)
    assert asyncio.run(CaptionInventoryVerifier(-1001)(m))==(key,)

def test_punctuation_without_matching_filename_is_ambiguous():
    caption="EPLAN EDZ | Siemens\nPart: A,B\nFile: other.edz\nSHA-256: "+"a"*64
    m=NS(chat_id=-1001,file=NS(name="A.edz"),raw_text=caption)
    with pytest.raises(ValueError):
        asyncio.run(CaptionInventoryVerifier(-1001)(m))
