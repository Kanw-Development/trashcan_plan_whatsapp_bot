// Small HTTP interface for main.py. Listens on this machine only.
import http from "node:http";
import * as baileys from "baileys";
import pino from "pino";
import QRCode from "qrcode";
import { WhatsApp } from "./whatsapp.mjs";

const PORT = Number(process.env.WHATSAPP_PORT || 8098);
const wa = new WhatsApp(baileys, process.env.WHATSAPP_AUTH_DIR || "/data/whatsapp", pino({ level: "error" }));

const routes = {
  "GET /status": async () => ({
    state: wa.state,
    error: wa.error,
    account: wa.state === "connected" ? wa.sock.user?.name || wa.sock.user?.id.split(/[:@]/)[0] : null,
    qr: wa.qr && await QRCode.toDataURL(wa.qr, { width: 300 }),
  }),
  "GET /groups": () => wa.groups(),
  "POST /link": () => wa.link(),
  "POST /unlink": () => wa.unlink(),
  "POST /send": ({ group, text }) => wa.send(group, text),
};

http.createServer(async (req, res) => {
  let status = 200, result;
  try {
    const route = routes[`${req.method} ${req.url}`];
    if (!route) throw new Error("Not found");
    let body = "";
    for await (const chunk of req) body += chunk;
    result = await route(body ? JSON.parse(body) : {});
  } catch (err) {
    status = 500;
    result = { error: err.message, maybe_sent: Boolean(err.maybeSent) };
  }
  res.writeHead(status, { "Content-Type": "application/json" });
  res.end(JSON.stringify(result ?? {}));
}).listen(PORT, "127.0.0.1");

wa.resume().catch(err => {
  console.error(err);
  wa.error = err.message;
});
