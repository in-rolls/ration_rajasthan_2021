"""Offline tests with synthetic HTML only."""

import csv
import gzip
import os
import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qs

from scrapy import Request
from scrapy.http import HtmlResponse

from scripts.items import RationCardItem
from scripts.pipelines import RationPipeline
from scripts.spiders.ration import RationNewsSpider


def page(html, **meta):
    url = "https://example.invalid/"
    return HtmlResponse(
        url,
        body=f"<form method=post>{html}</form>",
        encoding="utf-8",
        request=Request(url, meta=meta),
    )


class TestExports(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(folder.name)

    def test_districts(self):
        rows = "".join(f"""<tr><td>{i+1}.</td><td>
            <input id="grdDistrict_hdnDistrictCode_{i}" value="D{i}">
            <a id="grdDistrict_lnkRural_{i}" href="post('R{i+1}','')">1</a>
            <a id="grdDistrict_lnkUrban_{i}" href="post('U{i+1}','')">1</a>
            </td></tr>""" for i in range(2))
        for sector, districts, expected in [
            ("all", "1", ["R1", "U1"]),
            ("all", "2", ["R2", "U2"]),
            ("urban", "1", ["U1"]),
            ("rural", "2", ["R2"]),
            ("all", None, ["R1", "R2", "U1", "U2"]),
        ]:
            with self.subTest(sector=sector, districts=districts):
                spider = RationNewsSpider(filter=sector, districts=districts)
                output = list(spider.parse(page(f"<table>{rows}</table>")))
                targets = [
                    parse_qs(x.body.decode())["__EVENTTARGET"][0]
                    for x in output
                    if isinstance(x, Request)
                ]
                self.assertEqual(len(output) - len(targets), 2)
                self.assertEqual(targets, expected)

    def test_only_urban_links(self):
        spider = RationNewsSpider(filter="all", districts="2")
        html = """<table><tr><td>2.</td><td>
        <input id="grdDistrict_hdnDistrictCode_1" value="D1">
        <a id="grdDistrict_lnkUrban_1" href="post('U2','')">1</a>
        </td></tr></table>"""
        district, request = spider.parse(page(html))
        self.assertEqual(district["District_Code"], "D1")
        self.assertEqual(request.meta["src"], "urban")

    def test_cached_photo(self):
        fps = dict.fromkeys(
            "District_Code Block_Code Panchayat_Code Village_Code "
            "Nagarpalika_Code Ward_Code FPS_Code".split(),
            "X",
        )
        html = """<table><tr><td>
        <a id="grdFPS_lnkGo_0" href="post('detail','')">1</a>
        <input id="grdFPS_hdnUnique_RC_ID_0" value="test">
        </td></tr></table>"""
        spider = RationNewsSpider()
        for sector, parse in [
            ("urban", spider.parse_urbanfps),
            ("rural", spider.parse_fps),
        ]:
            path = Path("html", sector, "test.jpg")
            path.parent.mkdir(parents=True)
            path.touch()
            for detail, count in [("no", 0), ("yes", 1)]:
                with self.subTest(sector=sector, detail=detail):
                    spider.detail = detail
                    output = parse(page(html, item=fps, cookiejar="X"))
                    self.assertEqual(sum(isinstance(x, Request) for x in output), count)

    def test_transaction_without_photo(self):
        spider = RationNewsSpider()
        card = RationCardItem()
        card["Ration_Card_Number"] = "test"
        html = """
        <table id="grdFamilyDetail"><tr><td>1</td><td>A</td><td>1</td>
        <td>B</td><td>C</td></tr></table>
        <table id="GV_PosTransaction"><tr><td>123</td><td>2021-01-01</td>
        <td>X</td><td>Y</td><td>7</td></tr></table>"""
        pipeline = RationPipeline()
        pipeline.open_spider(spider)
        try:
            for item in spider.parse_detail(page(html, item=card)):
                pipeline.process_item(item, spider)
        finally:
            pipeline.close_spider(spider)
        with gzip.open("rationcardtransaction.csv.gz", "rt") as stream:
            (row,) = csv.DictReader(stream)
        self.assertEqual(row["Quantity_of_Food"], "7")
        self.assertEqual(row["Ration_Card_Number"], "test")

    def test_preserve_prior_batch(self):
        path = Path("urbanrationcardtransaction.csv.gz")
        path.write_bytes(b"prior")
        pipeline = RationPipeline()
        with self.assertRaises(FileExistsError):
            pipeline.open_spider(RationNewsSpider())
        self.assertEqual(path.read_bytes(), b"prior")
        self.assertFalse(Path("district.csv.gz").exists())
