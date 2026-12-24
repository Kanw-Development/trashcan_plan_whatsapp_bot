// Keeps one WhatsApp connection open as a linked device.
import { rm } from "node:fs/promises";

const ACK_TIMEOUT = 45_000;
const MAX_DELAY = 5 * 60_000;

export class SendError extends Error {
  constructor(message, maybeSent = false) {
    super(message);
    this.maybeSent = maybeSent;
  }
}

export class WhatsApp {
  // state: unlinked | connecting | qr | connected
  state = "unlinked";
  qr = null;
  error = null;
  attempts = 0;

  constructor(baileys, authDir, logger, ackTimeout = ACK_TIMEOUT) {
    Object.assign(this, { baileys, authDir, logger, ackTimeout });
  }

  /** Reconnect after a restart, but only if an account was linked before. */
  async resume() {
    const { state } = await this.baileys.useMultiFileAuthState(this.authDir);
    if (state.creds.me) await this.connect();
  }

  /** Start linking a phone. Does nothing if a connection exists or is being made. */
  async link() {
    if (this.state !== "unlinked") return;
    this.error = null;
    await this.connect();
  }

  async connect() {
    clearTimeout(this.timer);
    this.state = "connecting";
    try {
      const { state, saveCreds } = await this.baileys.useMultiFileAuthState(this.authDir);
      const sock = this.baileys.makeWASocket({
        auth: state,
        logger: this.logger,
        markOnlineOnConnect: false, // otherwise the phone stops showing notifications
        syncFullHistory: false,
        ...(this.version && { version: this.version }),
      });
      this.sock = sock;
      sock.ev.on("creds.update", saveCreds);
      sock.ev.on("connection.update", update => {
        if (sock === this.sock) this.onUpdate(update, state.creds).catch(err => this.retry(err.message));
      });
    } catch (err) {
      this.retry(err.message);
    }
  }

  async onUpdate({ connection, qr, lastDisconnect }, creds) {
    if (qr) {
      this.state = "qr";
      this.qr = qr;
    }
    if (connection === "open") {
      Object.assign(this, { state: "connected", qr: null, error: null, attempts: 0 });
      console.log("WhatsApp connected");
    }
    if (connection !== "close") return;

    this.sock = null;
    this.qr = null;
    const code = lastDisconnect?.error?.output?.statusCode;
    const reason = `${lastDisconnect?.error?.message ?? "connection closed"} (${code ?? "no code"})`;
    console.log(`WhatsApp disconnected: ${reason}`);
    if (code === 515) return this.connect(); // normal step right after scanning the code
    if (code === 401) {
      await this.forget();
      this.error = "WhatsApp has unlinked this device. Please link it again.";
    } else if (code === 405) {
      // WhatsApp no longer accepts the built-in web version: ask for the current one.
      this.version = (await this.baileys.fetchLatestWaWebVersion()).version;
      this.retry(reason);
    } else if (!creds.me) {
      this.state = "unlinked"; // nobody scanned the code; wait for the next click
      this.error = `Linking was not completed: ${reason}`;
    } else {
      this.retry(reason);
    }
  }

  retry(reason) {
    this.state = "connecting";
    this.error = reason;
    clearTimeout(this.timer);
    this.timer = setTimeout(() => this.connect(), Math.min(5000 * 2 ** this.attempts++, MAX_DELAY));
  }

  async forget() {
    clearTimeout(this.timer);
    this.sock = null;
    this.qr = null;
    this.state = "unlinked";
    await rm(this.authDir, { recursive: true, force: true });
  }

  async unlink() {
    const sock = this.sock;
    this.sock = null; // ignore the events caused by logging out
    try {
      await sock?.logout();
    } catch (err) {
      console.log(`Logout failed: ${err.message}`);
    }
    await this.forget();
    this.error = null;
  }

  requireConnection() {
    if (this.state === "connected") return this.sock;
    throw new SendError(this.state === "connecting"
      ? `WhatsApp is not connected at the moment${this.error ? `: ${this.error}` : ""}`
      : "WhatsApp is not linked");
  }

  async groups() {
    const groups = Object.values(await this.requireConnection().groupFetchAllParticipating());
    return groups.map(g => ({ id: g.id, name: g.subject || g.id })).sort((a, b) => a.name.localeCompare(b.name));
  }

  /** Resolves only once WhatsApp's server has confirmed the message. */
  async send(group, text) {
    const sock = this.requireConnection();
    const messageId = this.baileys.generateMessageIDV2(sock.user?.id);
    let onAck, timer;
    const ack = new Promise((resolve, reject) => {
      onAck = node => {
        if (node.attrs.id !== messageId) return;
        if (node.attrs.error) reject(new SendError(`WhatsApp rejected the message (error ${node.attrs.error})`));
        else resolve();
      };
      sock.ws.on("CB:ack,class:message", onAck);
      timer = setTimeout(() => reject(new SendError("WhatsApp did not confirm the message", true)), this.ackTimeout);
    });
    try {
      // The timeout also covers a send that hangs.
      await Promise.race([ack, sock.sendMessage(group, { text }, { messageId }).then(() => ack)]);
    } finally {
      clearTimeout(timer);
      sock.ws.off("CB:ack,class:message", onAck);
    }
  }
}
