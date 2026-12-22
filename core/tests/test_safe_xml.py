# C12-11：外部 XML（RSS、CalDAV）限体积、拒绝实体声明
import xml.etree.ElementTree as ET

import pytest

from pam.base import safe_xml

BOMB = b'<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;">]><r>&b;&b;&b;</r>'


def test_entity_declarations_are_refused():
    with pytest.raises(ET.ParseError):
        safe_xml.fromstring(BOMB)
    with pytest.raises(safe_xml.UnsafeXML):
        safe_xml.fromstring(BOMB.decode())


def test_oversize_is_refused():
    with pytest.raises(safe_xml.UnsafeXML):
        safe_xml.fromstring(b"<r>" + b"x" * 200 + b"</r>", max_bytes=100)


def test_ordinary_feed_and_plain_doctype_parse():
    assert safe_xml.fromstring(b'<?xml version="1.0"?><rss><channel><item><title>t</title></item></channel></rss>').find(".//title").text == "t"
    assert safe_xml.fromstring(b'<!DOCTYPE rss PUBLIC "-//x//y" "http://x/y.dtd"><rss/>').tag == "rss"


async def test_feed_and_calendar_use_the_safe_parser(app):
    import inspect

    from pam.feeds import feed_stream
    from pam.tools import calendar

    assert "ET.fromstring" not in inspect.getsource(feed_stream) and "ET.fromstring" not in inspect.getsource(calendar)
