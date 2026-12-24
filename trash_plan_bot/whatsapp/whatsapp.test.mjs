// Run with: node --test (in this folder). Uses a fake in place of WhatsApp.
import assert from "node:assert/strict";
import { EventEmitter } from "node:events";
import { existsSync, mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { WhatsApp } from "./whatsapp.mjs";

function setup({ me, ack } = {}) {
  const sockets = [], dir = mkdtempSync(join(tmpdir(), "wa-"));
  const wa = new WhatsApp({
    useMultiFileAuthState: async () => ({ state: { creds: { me } }, saveCreds() {} }),
    generateMessageIDV2: () => "ID1",
    fetchLatestWaWebVersion: async () => ({ version: [2, 3000, 9] }),
    makeWASocket(config) {
      const sock = { config, ev: new EventEmitter(), ws: new EventEmitter(), user: { id: "49:1@s" }, sent: [] };
      sock.sendMessage = async (...args) => {
        sock.sent.push(args);
        if (ack) setImmediate(() => sock.ws.emit("CB:ack,class:message", { attrs: { id: "ID1", ...ack } }));
      };
      sockets.push(sock);
      return sock;
    },
  }, dir, null, 50);
  const update = async u => { sockets.at(-1).ev.emit("connection.update", u); await new Promise(r => setTimeout(r, 20)); };
  const close = statusCode => update({ connection: "close", lastDisconnect: { error: { message: "x", output: { statusCode } } } });
  return { wa, sockets, dir, update, close };
}

test("linking: QR code, restart after the scan, connected", async () => {
  const { wa, sockets, update, close } = setup();
  await wa.resume();
  assert.equal(sockets.length, 0); // nothing linked yet, so no connection
  await wa.link();
  await update({ qr: "abc" });
  assert.deepEqual([wa.state, wa.qr], ["qr", "abc"]);
  await close(515);
  assert.equal(sockets.length, 2);
  await update({ connection: "open" });
  assert.deepEqual([wa.state, wa.qr], ["connected", null]);
});

test("QR code not scanned: stops until the next click", async () => {
  const { wa, close, sockets } = setup();
  await wa.link();
  await close(408);
  assert.equal(wa.state, "unlinked");
  assert.equal(sockets.length, 1);
});

test("connection loss is retried, being unlinked deletes the login", async () => {
  const { wa, dir, close } = setup({ me: {} });
  await wa.resume();
  await close(428);
  assert.equal(wa.state, "connecting");
  await wa.connect();
  await close(401);
  assert.equal(wa.state, "unlinked");
  assert.equal(existsSync(dir), false);
});

test("outdated web version is replaced", async () => {
  const { wa, sockets, close } = setup({ me: {} });
  await wa.resume();
  await close(405);
  await wa.connect();
  assert.deepEqual(sockets.at(-1).config.version, [2, 3000, 9]);
  clearTimeout(wa.timer);
});

test("send succeeds only when the server confirms", async () => {
  for (const [ack, check] of [
    [{}, null],
    [{ error: "403" }, e => !e.maybeSent && /rejected/.test(e.message)],
    [undefined, e => e.maybeSent],
  ]) {
    const { wa, sockets, update } = setup({ me: {}, ack });
    await assert.rejects(wa.send("1@g.us", "hi"), e => !e.maybeSent);
    await wa.resume();
    await update({ connection: "open" });
    if (check) await assert.rejects(wa.send("1@g.us", "hi"), check);
    else await wa.send("1@g.us", "hi");
    assert.deepEqual(sockets[0].sent, [["1@g.us", { text: "hi" }, { messageId: "ID1" }]]);
  }
});
