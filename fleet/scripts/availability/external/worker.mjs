// relay.py as one temporary Cloudflare Worker with one Durable Object.
//
//   GET  /availability/health, /availability/guest.py   POST /availability            as in relay.py
//   POST /availability/operator                         one order signed by external.py
//
// A deployment does nothing until its operator activates it, and only before BEFORE. It ends with
// `seal`, or by itself after SECONDS, and never returns. The configuration holds no secret: only the public half of the operator
// key. It makes no outgoing request, cannot sign a receipt and calls no provider.
// See tests/cloud/rc62/external/README.md.
import { DurableObject } from "cloudflare:workers";
import { createHash, createHmac, timingSafeEqual } from "node:crypto";
import program from "./guest.txt";

const HEX = /^[a-f0-9]{64}$/;
const NAME = /^[a-z0-9][a-z0-9-]{0,39}$/;
const LIFE = 48 * 3600; // as in relay.py, in seconds like every time here
const ENROLL = 24 * 3600;
const LOOKBACK = 600;
const WAIT = 20;
const BODY = 1 << 15;
const HELD = 64;
const VARIANTS = 2;
const FRESH = 120; // largest difference between the clock of the operator and this one
const MARGIN = 600; // every generation gets its signed stop before the destination ends
const IDENTITY = ["environmentId", "externalId", "generation", "name"];

const SCHEMA = `
CREATE TABLE IF NOT EXISTS destination (id INTEGER PRIMARY KEY, instance TEXT, mode TEXT, until REAL);
CREATE TABLE IF NOT EXISTS seen (nonce TEXT PRIMARY KEY, at REAL) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS generations (name TEXT, generation INTEGER, state TEXT, ticket TEXT, until REAL,
  enrolment TEXT, key TEXT, count TEXT DEFAULT '0', polled REAL, PRIMARY KEY (name, generation)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS jobs (trial TEXT, idx INTEGER, challenge TEXT, workers TEXT, expires REAL,
  PRIMARY KEY (trial, idx)) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS recent ON jobs (expires);
CREATE TABLE IF NOT EXISTS answers (trial TEXT, idx INTEGER, name TEXT, generation INTEGER, status TEXT,
  mac TEXT, receipt TEXT, PRIMARY KEY (trial, idx, name, generation, mac)) WITHOUT ROWID;`;

class Refused extends Error {}

const need = (ok, reason) => {
  if (!ok) throw new Refused(reason);
};
const integer = (v, low, high) => Number.isInteger(v) && low <= v && v <= high;
const plain = (v) => v !== null && typeof v === "object" && !Array.isArray(v);
const sha = (text) => createHash("sha256").update(text).digest("hex");
const clock = () => Date.now() / 1000;
const round = (v, digits) => Number(v.toFixed(digits));

// Python signs the exact text of its numbers. JavaScript would change 1.0 and any count above 2^53,
// so signed content is kept and returned as the text that arrived.
class Raw {
  constructor(text) {
    this.text = text;
  }
}

/** The same text that `canonical` of guest.py gives for the values used here. */
function canonical(v) {
  if (v instanceof Raw) return v.text;
  if (Array.isArray(v)) return `[${v.map(canonical).join()}]`;
  if (plain(v)) {
    const keys = Object.keys(v).filter((k) => v[k] !== undefined).sort();
    return `{${keys.map((k) => `${canonical(k)}:${canonical(v[k])}`).join()}}`;
  }
  return JSON.stringify(v).replace(/[\u007f-\uffff]/g, (c) => "\\u" + c.charCodeAt(0).toString(16).padStart(4, "0"));
}

/** Text of each member of an object, or element of a list. JSON.parse has already accepted the text. */
function parts(text) {
  const found = [];
  let depth = 0, quoted = false, start = 0, colon = -1;
  for (let i = 0; i < text.length; i++) {
    const c = text[i];
    if (quoted) {
      if (c === "\\") i++;
      else if (c === '"') quoted = false;
    } else if (c === '"') quoted = true;
    else if (c === "{" || c === "[") {
      if (++depth === 1) start = i + 1;
    } else if (c === ":" && depth === 1 && colon < 0) colon = i;
    else if (c === "," || c === "}" || c === "]") {
      if (depth === 1) {
        const item = colon < 0 ? text.slice(start, i).trim() : [text.slice(start, colon).trim(), text.slice(colon + 1, i).trim()];
        if (item !== "") found.push(item);
        start = i + 1;
        colon = -1;
      }
      if (c !== ",") depth--;
    }
  }
  return found;
}

function members(text) {
  const list = parts(text), found = new Map(list);
  need(found.size === list.length, "refused"); // a repeated name has two readings
  return found;
}

const mac = (key, side, text) => createHmac("sha256", Buffer.from(key, "hex")).update(`${side}\0${text}`).digest("hex");

const seal = (key, side, doc) => canonical({ ...doc, mac: mac(key, side, canonical(doc)) });

function sealed(key, side, text) {
  const all = members(text), given = JSON.parse(all.get('"mac"') ?? "null");
  if (typeof given !== "string" || !HEX.test(given)) return false;
  all.delete('"mac"');
  const body = `{${[...all].map(([k, v]) => `${k}:${v}`).join()}}`;
  return timingSafeEqual(Buffer.from(mac(key, side, body)), Buffer.from(given));
}

function generation(q) {
  need(plain(q) && typeof q.name === "string" && NAME.test(q.name), "request_invalid");
  need(integer(q.generation, 1, 1_000_000), "request_invalid");
  return [q.name, q.generation];
}

function seconds(value, limit) {
  need(typeof value === "number" && value > 0 && value <= limit, "request_invalid");
  return value;
}

function slot(q) {
  need(typeof q.trial === "string" && /^[a-f0-9]{16}$/.test(q.trial), "request_invalid");
  need(integer(q.index, 0, 99999), "request_invalid");
  return [q.trial, q.index];
}

export class Destination extends DurableObject {
  constructor(ctx, env) {
    super(ctx, env);
    this.waiting = new Set();
    this.held = 0;
    this.meter = { since: round(clock(), 0), calls: 0, rowsRead: 0, rowsWritten: 0 };
    this.rows(SCHEMA);
  }

  rows(q, ...args) {
    const cursor = this.ctx.storage.sql.exec(q, ...args), found = cursor.toArray();
    this.meter.rowsRead += cursor.rowsRead;
    this.meter.rowsWritten += cursor.rowsWritten;
    return found;
  }

  once(work) {
    return this.ctx.storage.transactionSync(work);
  }

  row([name, number]) {
    return this.rows("SELECT * FROM generations WHERE name=? AND generation=?", name, number)[0];
  }

  update([name, number], values) {
    const fields = Object.keys(values).map((k) => `${k}=?`).join();
    this.rows(`UPDATE generations SET ${fields} WHERE name=? AND generation=?`, ...Object.values(values), name, number);
  }

  /** Until something changes, or for this many seconds. */
  change(left) {
    return new Promise((done) => {
      const wake = () => {
        clearTimeout(timer);
        this.waiting.delete(wake);
        done();
      };
      const timer = setTimeout(wake, Math.max(0, left * 1000));
      this.waiting.add(wake);
    });
  }

  changed() {
    for (const wake of [...this.waiting]) wake();
  }

  async hold(work) {
    if (this.held >= HELD) throw new Error("busy");
    this.held++;
    try {
      return await work();
    } finally {
      this.held--;
    }
  }

  // Life of the destination: inactive, active, paused, sealed. The last one is final.

  me(now) {
    const [d] = this.rows("SELECT * FROM destination");
    if (d && d.mode !== "sealed" && now >= d.until) {
      this.erase();
      return { ...d, mode: "sealed" };
    }
    return d ?? { instance: null, mode: now < Number(this.env.BEFORE) ? "inactive" : "sealed", until: null };
  }

  /** One step: nobody can see erased data and a destination that still accepts work. */
  erase() {
    this.once(() => {
      for (const table of ["generations", "jobs", "answers"]) this.rows(`DELETE FROM ${table}`);
      this.rows("INSERT OR IGNORE INTO destination VALUES (1,NULL,'sealed',0)");
      this.rows("UPDATE destination SET mode='sealed'");
    });
    this.changed();
  }

  async alarm() {
    const d = this.me(clock());
    if (d.mode !== "sealed") await this.ctx.storage.setAlarm(d.until * 1000);
  }

  /** The limit is written once. Neither another order nor another deployment can extend it. */
  async activate(q, now) {
    const d = this.me(now);
    need(d.mode !== "sealed", "sealed");
    if (d.mode === "inactive") {
      const instance = [...crypto.getRandomValues(new Uint8Array(16))].map((b) => b.toString(16).padStart(2, "0")).join("");
      this.rows("INSERT INTO destination VALUES (1,?,'active',?)", instance, now + Number(this.env.SECONDS));
    } else this.rows("UPDATE destination SET mode='active'");
    await this.ctx.storage.setAlarm(this.me(now).until * 1000);
    return this.look(q, now);
  }

  pause(q, now) {
    const d = this.me(now);
    need(["active", "paused"].includes(d.mode), d.mode);
    this.rows("UPDATE destination SET mode='paused'");
    return this.look(q, now);
  }

  /** Erase everything and stay closed. Refused while a VM may still be working, unless abandoned. */
  seal(q, now) {
    if (this.me(now).mode === "sealed") return { ...this.look(q, now), abandoned: [] };
    const live = this.live(now);
    need(!live.length || q.abandon === true, "generation_live " + live.join(" "));
    this.erase();
    return { ...this.look(q, now), abandoned: live };
  }

  live(now) {
    return this.rows("SELECT name, generation, state, until FROM generations ORDER BY name, generation")
      .filter((r) => ["expected", "enrolled", "open", "closing"].includes(r.state) && now < r.until)
      .map((r) => `${r.name}-g${r.generation}`);
  }

  look(_, now) {
    const { instance, mode, until } = this.me(now);
    return { mode, instance, until, live: this.live(now), build: this.env.BUILD, laboratory: this.env.LABORATORY === "yes",
             meter: this.meter }; // prettier-ignore
  }

  // Operator

  ticket(q, now, limit) {
    const ident = generation(q);
    need(typeof q.ticket === "string" && HEX.test(q.ticket), "request_invalid");
    const until = now + seconds(q.ttl, ENROLL), row = this.row(ident);
    if (row) {
      need(row.ticket === q.ticket, "generation_exists");
      return this.shown(row, now);
    }
    need(until <= limit - MARGIN, "beyond_destination_limit");
    const [{ newest }] = this.rows("SELECT max(generation) AS newest FROM generations WHERE name=?", ident[0]);
    need(newest === null || ident[1] > newest, "generation_stale");
    this.rows("INSERT INTO generations (name, generation, state, ticket, until) VALUES (?,?,'expected',?,?)", ...ident, q.ticket, until);
    return this.shown(this.row(ident), now);
  }

  enrolment(q) {
    const row = this.row(generation(q));
    return { enrolment: row?.enrolment ? new Raw(row.enrolment) : null };
  }

  open(q, now, limit) {
    const ident = generation(q);
    need(typeof q.key === "string" && HEX.test(q.key), "request_invalid");
    // The turn is already spent, so a longer authorization is cut and not refused. `status` shows `until`.
    const until = Math.min(now + seconds(q.ttl, LIFE), limit - MARGIN), row = this.row(ident);
    need(row, "generation_unknown");
    need(["expected", "enrolled", "open"].includes(row.state), "generation_" + row.state);
    if (row.state === "open") need(row.key === q.key, "key_mismatch");
    else {
      need(until > now, "beyond_destination_limit");
      this.update(ident, { state: "open", key: q.key, until });
    }
    return this.shown(this.row(ident), now);
  }

  close(q, now) {
    const ident = generation(q), row = this.row(ident);
    need(row, "generation_unknown");
    if (row.state === "open") this.update(ident, { state: "closing" });
    else if (["expected", "enrolled"].includes(row.state)) this.update(ident, { state: "revoked" });
    return this.shown(this.row(ident), now);
  }

  revoke(q, now) {
    const ident = generation(q);
    need(this.row(ident), "generation_unknown");
    this.update(ident, { state: "revoked", key: null });
    return this.shown(this.row(ident), now);
  }

  status(_, now) {
    const rows = this.rows("SELECT * FROM generations ORDER BY name, generation");
    const { instance, laboratory, mode, until } = this.look(null, now);
    return { origin: this.env.ORIGIN, instance, laboratory, mode, until, generations: rows.map((r) => this.shown(r, now)) };
  }

  shown(row, now) {
    const live = ["expected", "enrolled", "open", "closing"].includes(row.state);
    return {
      name: row.name,
      generation: row.generation,
      polledAgo: row.polled === null ? null : round(now - row.polled, 1),
      stopAnswered: ["closed", "expired"].includes(row.state), // only a poll signed by the VM leaves these two
      enrolled: row.enrolment !== null,
      state: live && now >= row.until ? "expired" : row.state,
      until: row.until,
    };
  }

  put(q, now) {
    const key = slot(q);
    need(typeof q.challenge === "string" && /^[a-f0-9]{32}$/.test(q.challenge) && Array.isArray(q.workers), "request_invalid");
    for (const w of q.workers) {
      generation(w);
      need(Object.keys(w).sort().join() === IDENTITY.join() && IDENTITY.every((k) => k === "generation" || typeof w[k] === "string"),
           "request_invalid"); // prettier-ignore
    }
    const expires = now + seconds(q.deadline, 120);
    const [row] = this.rows("SELECT challenge FROM jobs WHERE trial=? AND idx=?", ...key);
    need(!row || row.challenge === q.challenge, "challenge_reused");
    if (!row) {
      this.rows("INSERT INTO jobs VALUES (?,?,?,?,?)", ...key, q.challenge, canonical(q.workers), expires);
      this.changed();
    }
  }

  take(q, now) {
    const [trial, index] = slot(q), looked = q.lookup ?? [];
    need(Array.isArray(looked) && looked.every((x) => integer(x?.index, 0, 99999)), "request_invalid");
    const wanted = new Set([index, ...looked.map((x) => x.index)]);
    const mine = this.rows("SELECT * FROM answers WHERE trial=? AND idx>=?", trial, Math.min(...wanted)).filter((r) => wanted.has(r.idx));
    const have = new Set(mine.filter((r) => r.idx === index).map((r) => `${r.name} ${r.generation}`));
    const asked = new Set(q.workers.map((w) => `${w.name} ${w.generation}`));
    return {
      instance: this.me(now).instance,
      receipts: mine.filter((r) => r.receipt).map((r) => new Raw(r.receipt)),
      notes: [...new Set(mine.filter((r) => !r.receipt).map((r) => r.status))].sort(),
      polled: this.rows("SELECT name, generation, polled FROM generations")
        .filter((r) => r.polled !== null && asked.has(`${r.name} ${r.generation}`))
        .map((r) => [r.name, r.generation, round(now - r.polled, 1)]),
      complete: asked.size > 0 && [...asked].every((w) => have.has(w)),
    };
  }

  ask(q, now) {
    const end = now + seconds(q.deadline, 120);
    this.put(q, now);
    return this.hold(async () => {
      for (;;) {
        const got = this.take(q, clock()), left = end - clock();
        if (got.complete || left <= 0) return got;
        await this.change(left);
      }
    });
  }

  /** The signature was checked by the front. Here the order must also be recent and new. */
  async operator(text) {
    return this.answer(async (now) => {
      const m = JSON.parse(text);
      need(plain(m) && m.origin === this.env.ORIGIN && plain(m.request), "refused");
      need(typeof m.at === "number" && Math.abs(now - m.at) <= FRESH, "clock");
      need(typeof m.nonce === "string" && /^[a-f0-9]{32}$/.test(m.nonce), "refused");
      this.rows("DELETE FROM seen WHERE at<?", now - 3 * FRESH);
      need(!this.rows("SELECT 1 FROM seen WHERE nonce=?", m.nonce).length, "repeated");
      this.rows("INSERT INTO seen VALUES (?,?)", m.nonce, now);
      const over = ["look", "activate", "pause", "seal"], relay = ["ticket", "enrolment", "open", "close", "revoke", "status", "ask"];
      need([...over, ...relay].includes(m.operation), "refused");
      const d = this.me(now);
      if (relay.includes(m.operation)) need(["active", "paused"].includes(d.mode), d.mode);
      return canonical({ nonce: m.nonce, reply: await this[m.operation](m.request, now, d.until) });
    });
  }

  // VM

  enroll(m, text, now) {
    const ident = generation(m.identity), row = this.row(ident);
    need(row && row.ticket === sha(String(m.ticket)), "refused");
    if (row.enrolment === null) {
      need(row.state === "expected" && now < row.until, "refused");
      this.update(ident, { state: "enrolled", enrolment: text });
    } else need(row.enrolment === text, "ticket_used");
    return canonical({ enrolled: true });
  }

  receive(m, text, now) {
    const ident = generation(m), row = this.row(ident);
    need(row?.key && sealed(row.key, "vm", text), "refused");
    const all = members(text), count = all.get('"count"');
    need(/^[1-9][0-9]{0,29}$/.test(count ?? "") && Array.isArray(m.answers), "refused");
    if (BigInt(count) <= BigInt(row.count)) return [row.key, { count: new Raw(count), after: new Raw(row.count) }];
    const stop = row.state === "closing" || now >= row.until;
    this.once(() => {
      this.update(ident, { count, polled: now, ...(stop && { state: row.state === "closing" ? "closed" : "expired", key: null }) });
      parts(all.get('"answers"')).slice(0, 8).forEach((raw, i) => this.keep(ident, m.answers[i], raw));
    });
    if (m.answers.length) this.changed();
    return [row.key, { count: new Raw(count), stop, jobs: [] }];
  }

  keep(ident, a, raw) {
    const key = slot(a), [job] = this.rows("SELECT workers FROM jobs WHERE trial=? AND idx=?", ...key);
    if (!job || !JSON.parse(job.workers).some((w) => w.name === ident[0] && w.generation === ident[1])) return;
    const receipt = plain(a.receipt) ? a.receipt : null, text = receipt && members(raw).get('"receipt"');
    if (receipt && (text.length > 4096 || receipt.name !== ident[0] || receipt.generation !== ident[1])) return;
    const [{ n }] = this.rows("SELECT count(*) AS n FROM answers WHERE trial=? AND idx=? AND name=? AND generation=?", ...key, ...ident);
    if (n >= VARIANTS) return;
    this.rows("INSERT OR IGNORE INTO answers VALUES (?,?,?,?,?,?,?)", ...key, ...ident, String(a.status).slice(0, 40),
              receipt ? String(receipt.mac).slice(0, 64) : "", text); // prettier-ignore
  }

  jobs([name, number], now) {
    return this.rows(
      "SELECT * FROM jobs j WHERE expires>? AND NOT EXISTS (SELECT 1 FROM answers a WHERE a.trial=j.trial AND a.idx=j.idx" +
        " AND a.name=? AND a.generation=?) ORDER BY expires DESC", now - LOOKBACK, name, number) // prettier-ignore
      .filter((r) => JSON.parse(r.workers).some((w) => w.name === name && w.generation === number))
      .slice(0, 8)
      .map((r) => ({
        trial: r.trial, index: r.idx, challenge: r.challenge, workers: new Raw(r.workers),
        ttl: Math.max(0, round(r.expires - now, 3)), lookup: r.expires > now ? undefined : true,
      })); // prettier-ignore
  }

  async poll(m, text, now) {
    const [key, reply] = this.receive(m, text, now), ident = generation(m);
    const end = now + (typeof m.wait === "number" ? Math.min(m.wait, WAIT) : 0);
    if (reply.after || reply.stop) return seal(key, "relay", reply);
    return this.hold(async () => {
      for (;;) {
        reply.jobs = this.jobs(ident, clock());
        const left = end - clock();
        if (reply.jobs.length || left <= 0) return seal(key, "relay", reply);
        await this.change(left);
      }
    });
  }

  vm(text) {
    return this.answer((now) => {
      const { mode } = this.me(now);
      if (mode !== "active") {
        // 403 is definite and lets the executor leave. Any other code makes it try again.
        need(mode !== "sealed", "sealed");
        return [503, "{}"];
      }
      const m = JSON.parse(text);
      need(plain(m) && m.version === 1 && ["enroll", "poll"].includes(m.kind), "refused");
      need(m.kind === "poll" || plain(m.identity), "refused");
      return m.kind === "enroll" ? this.enroll(m, text, now) : this.poll(m, text, now);
    });
  }

  show(path) {
    this.meter.calls++;
    const { mode, instance } = this.me(clock());
    if (mode !== "active") return [mode === "sealed" ? 410 : 503, "{}"];
    return path === "/availability/health" ? [200, JSON.stringify({ instance })] : [200, program, "text/x-python"];
  }

  async answer(work) {
    this.meter.calls++;
    try {
      const got = await work(clock());
      return Array.isArray(got) ? got : [200, got];
    } catch (e) {
      if (e instanceof Refused) return [403, JSON.stringify({ refused: e.message })];
      if (e instanceof SyntaxError || e instanceof TypeError || e instanceof RangeError) return [403, '{"refused":"refused"}'];
      return [503, "{}"]; // nothing about the cause leaves here
    }
  }
}

// Front. A stranger without a valid path, size or operator signature never wakes the object.

async function signed(request, body, env) {
  const given = request.headers.get("x-fleet-signature") ?? "";
  if (!/^[A-Za-z0-9+/]{86}==$/.test(given)) return false;
  const key = await crypto.subtle.importKey("raw", Buffer.from(env.OPERATOR, "base64"), "Ed25519", false, ["verify"]);
  const text = Buffer.concat([Buffer.from("fleet-availability-operator\0"), Buffer.from(body)]);
  return crypto.subtle.verify("Ed25519", key, Buffer.from(given, "base64"), text);
}

async function route(request, env) {
  const url = new URL(request.url), object = env.DESTINATION.getByName("destination");
  if (url.origin !== env.ORIGIN || url.search) return [404, "{}"];
  if (request.method === "GET" && ["/availability/health", "/availability/guest.py"].includes(url.pathname))
    return object.show(url.pathname);
  if (request.method !== "POST" || !["/availability", "/availability/operator"].includes(url.pathname)) return [404, "{}"];
  const size = request.headers.get("content-length") ?? "";
  if (!/^[0-9]{1,5}$/.test(size) || Number(size) < 1 || Number(size) > BODY) return [403, '{"refused":"refused"}'];
  const body = await request.arrayBuffer(), text = new TextDecoder().decode(body);
  if (url.pathname === "/availability") return object.vm(text);
  return (await signed(request, body, env)) ? object.operator(text) : [403, '{"refused":"refused"}'];
}

export default {
  async fetch(request, env) {
    let found;
    try {
      found = await route(request, env);
    } catch {
      found = [503, "{}"];
    }
    const [status, body, type = "application/json"] = found;
    return new Response(body, {
      status,
      // The mark tells a removed Worker, which also gives 404, from this one.
      headers: { "content-type": type, "cache-control": "no-store", "x-fleet-destination": env.ID },
    });
  },
};
