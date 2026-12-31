"""Replay the published credit table through the exact browser program and policy."""
import copy
import json
from pathlib import Path
import shutil
import subprocess
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fleet_openai import ardia_ui as ui, ardia_local as local, protocol

HEADER = ["Credits per 1M tokens", "Input Tokens", "Cached input tokens", "Output Tokens"]
PRICE = "https://learn.chatgpt.com/docs/pricing"
PAGE = r"""
const input = JSON.parse(require("fs").readFileSync(0,"utf8"));
const run = new (Object.getPrototypeOf(async()=>{}).constructor)("page", input.program);
const element = visible => ({offsetWidth: visible?300:0,offsetHeight: visible?30:0});
const row = (cells,section) => ({...element(true), parentElement:{tagName:section},
  cells:cells.map(v=>({...element(v!==null),innerText:v||""}))});
const table = ([header,...rows])=>({...element(true),rows:[
  row(header, "THEAD"), ...rows.map(c=>row(c, "TBODY")), row(["GPT-6 Luna"], "TFOOT")]});
(async()=>{
  const results=[];
  for(const item of input.cases) {
    const calls=[];
    globalThis.document={querySelectorAll:s=>{
      if(s!=="table")throw Error("unsupported selector");
      return item.tables.map(table);
    }};
    const page={goto:async url=>{
      if (url!==[input.start,"https://chatgpt.com/"][calls.length]) throw Error("wrong navigation");
      calls.push(url); globalThis.location={href:item.redirect||url};
    },waitForSelector:async s=>{if(s!=="table")throw Error("selector");}, evaluate:async fn=>fn()};
    try {results.push({rows:await run(page),calls});}
    catch(e){results.push({error:e.message,calls});}
  }
  process.stdout.write(JSON.stringify(results));
})().catch(()=>process.exit(1));
"""


def fixture():
    rows = [[name, "200 credits", "10 credits", "1,000 credits"] for name in local.CATALOGUE]
    rows[local.CATALOGUE.index("GPT-6 Luna")][1:] = ["2.5 credits", "0.25 credits", "12.5 credits"]
    return [HEADER[:], *rows]


def replay(cases):
    p = subprocess.run(["node", "-e", PAGE], input=json.dumps(dict(start=PRICE, program=ui.PRICES, cases=cases)),
                       capture_output=True, timeout=10, check=True, text=True)
    return json.loads(p.stdout)


@unittest.skipUnless(shutil.which("node"), "node unavailable")
class Tariffs(unittest.TestCase):
    def test_exact_token_units_and_grouping(self):
        table = fixture()
        table[0] = [" Credits  per 1M\n tokens ", "INPUT TOKENS", "Cached input tokens", "Output tokens"]
        rows, = replay([dict(tables=[[["Model", "Plus", "Standard Business"]], table])])
        self.assertEqual(rows["calls"], [PRICE, "https://chatgpt.com/"])
        self.assertEqual(rows["rows"][0], [local.CATALOGUE[0], "200", "10", "1000"])
        self.assertIn(["GPT-6 Luna", "2.5", "0.25", "12.5"], rows["rows"])
        local.prices(rows["rows"])

    def test_wrong_page_table_unit_missing_column_or_bad_thousands(self):
        bad = [dict(tables=[]), dict(tables=[fixture(), fixture()]),
               dict(tables=[fixture()], redirect=PRICE+"?other=true")]
        for column, value in enumerate(["Credits per 1K tokens", "Image tokens", "Input tokens", "USD"]):
            table = fixture()
            table[0][column] = value
            bad.append(dict(tables=[table]))
        for token in ["0,1 credits", "0,100 credits", "10,00 credits", "1,000.5 USD", "1,000", "12",
                      "1e2 credits", "−1 credits", "1.25 credit per 1K", "0.1–0.5 credits", "0.02 credits *", None]:
            table = fixture()
            table[1][2] = token
            bad.append(dict(tables=[table]))
        bad.append(dict(tables=[[*fixture(), ["GPT-6 Luna", "2 credits"]]]))
        for index, result in enumerate(replay(bad)):
            with self.subTest(case=index):
                self.assertIn("error", result)
                self.assertEqual(result["calls"], [PRICE])

    def test_incomplete_duplicate_or_cheaper_model_cannot_pass(self):
        table = fixture()
        bad = [table[:-1], [*table, table[1]]]
        for pos in range(1, 4):
            altered = copy.deepcopy(table)
            altered[1][pos] = "0.01 credits"
            bad.append(altered)
        for index, result in enumerate(replay([dict(tables=[item]) for item in bad])):
            with self.subTest(case=index), self.assertRaises(protocol.Outcome):
                local.prices(result["rows"])

    def test_unfamiliar_or_cheaper_non_gpt_rows_must_not_disappear(self):
        extra = ["Daybreak Blue", "200 credits", "45 credits", "800 credits"]
        rows = [extra, ["Unreviewed", *extra[1:]], [extra[0], "1 credits", *extra[2:]]]
        results = replay([dict(tables=[[*fixture(), row]]) for row in rows])
        self.assertEqual(results[0]["rows"][-1], [extra[0], "200", "45", "800"])
        local.prices(results[0]["rows"])
        for result in results[1:]:
            with self.assertRaises(protocol.Outcome):
                local.prices(result["rows"])
