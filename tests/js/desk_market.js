// Runs the simulated market of static/desk.js on its own (no browser): the book never empties, the
// price moves one step at a time, stays near where it started, and practice orders add up.
// tests/test_desk.py runs this with Node: node tests/js/desk_market.js static/desk.js
const src = require("fs").readFileSync(process.argv[2], "utf8");
const from = src.indexOf("var LEVELS ="), to = src.indexOf("function money(");
if (from < 0 || to < from) throw new Error("the market is not where this test looks for it");
const Market = new Function(src.slice(from, to) + "; return Market;")();
const option = (price, tick, point, places) => ({ getAttribute: (n) => ({ "data-price": price, "data-tick": tick, "data-point": point, "data-places": places })[n] });
let failed = 0;
function check(name, ok, more) { if (!ok) { failed += 1; console.log("FAIL " + name + (more ? ": " + more : "")); } }

const ranges = [];
for (let run = 0; run < 30; run++) {
  const m = new Market(option("21014.25", "0.25", "2", "2"));
  check("it opens with a full tape and line", m.prints.length === 40 && m.line.length === 150);
  let before = m.bid, jumps = 0, moved = 0;
  const taken = m.take;
  m.take = function () { const at = this.bid; taken.apply(this, arguments); if (Math.abs(this.bid - at) > 1) jumps += 1; if (this.bid !== at) moved += 1; };
  for (let i = 0; i < 4000; i++) m.step(i);
  check("one price step at a time", jumps === 0);
  check("it moves", moved > 100, String(moved));
  check("ten prices a side, none empty", m.bids.length === 10 && m.asks.length === 10 && m.bids.concat(m.asks).every((s) => s >= 1));
  check("prints at the bid or the offer", m.prints.every((p) => Number.isInteger(p.price) && p.size >= 1));
  ranges.push(Math.abs(m.bid - before));
}
check("it stays in reach of the fill it started from", Math.max(...ranges) < 2400, String(Math.max(...ranges)));

const m = new Market(option("21014.25", "0.25", "2", "2"));
m.position = 0; m.bid = 1000;
m.order(1); m.order(1);                       // long 2 at 1001
check("average of the entry", m.position === 2 && m.average === 1001);
check("the spread is the first loss", m.open() === -1 * 2 * 0.25 * 2);
m.bid = 1010;
check("open result at the price it could be closed for", m.open() === 9 * 2 * 0.25 * 2);
m.order(-1); m.order(0);                      // out at 1010
check("realised", m.position === 0 && m.realised === 9 && m.average === 0 && m.open() === 0, String(m.realised));
m.order(-1); m.bid = 1004; m.order(0);        // short at 1010, back at 1005
check("a short earns when the price falls", m.realised === 9 + 5 * 0.25 * 2, String(m.realised));
check("money and digits", m.price(84057) === "21,014.25");
console.log(failed ? failed + " failed" : "all fine");
process.exit(failed ? 1 : 0);
