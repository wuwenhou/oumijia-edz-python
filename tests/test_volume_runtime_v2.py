import struct,zlib,pytest
from edzbot.volume_runtime_v2 import archive_length

def test_exact_header_length():
    payload=struct.pack("<QQI",100,20,0)
    header=b"7z\xbc\xaf\x27\x1c"+b"\x00\x04"+struct.pack("<I",zlib.crc32(payload))+payload
    assert archive_length(header)==152
    with pytest.raises(ValueError): archive_length(header[:-1])
    with pytest.raises(ValueError): archive_length(header[:20]+b"x"+header[21:])
