const { spawn } = require("child_process");
const fs = require("fs");
const net = require("net");
const os = require("os");
const path = require("path");

const ROOT_DIR = path.resolve(__dirname, "..");
const ENGINE_BIN = path.join(ROOT_DIR, "backend", "engine");
const GATEWAY_SCRIPT = path.join(ROOT_DIR, "gateway", "server.js");

const DB_PORT = 18081;
const WS_PORT = 13001;
const WS_URL = `ws://127.0.0.1:${WS_PORT}`;
const CLIENT_COUNT = 25;
const PUBLISH_COUNT = 1000;

function percentile(sorted, pct) {
  if (sorted.length === 0) return 0;
  const idx = Math.min(sorted.length - 1, Math.ceil((pct / 100) * sorted.length) - 1);
  return sorted[Math.max(0, idx)];
}

function waitForTcp(host, port, timeoutMs = 5000) {
  const deadline = Date.now() + timeoutMs;
  return new Promise((resolve, reject) => {
    const attempt = () => {
      const sock = net.createConnection({ host, port });
      sock.once("connect", () => {
        sock.destroy();
        resolve();
      });
      sock.once("error", () => {
        sock.destroy();
        if (Date.now() >= deadline) {
          reject(new Error(`Timeout waiting for TCP ${host}:${port}`));
        } else {
          setTimeout(attempt, 50);
        }
      });
    };
    attempt();
  });
}

function connectWsClient(onSetMessage) {
  return new Promise((resolve, reject) => {
    const ws = new WebSocket(WS_URL);
    let initialSyncReceived = false;
    const timer = setTimeout(() => {
      reject(new Error("WebSocket initial SYNC timeout"));
    }, 5000);

    ws.addEventListener("message", (event) => {
      const text = typeof event.data === "string" ? event.data : event.data.toString();
      if (!initialSyncReceived && text.startsWith("SYNC ")) {
        initialSyncReceived = true;
        clearTimeout(timer);
        resolve(ws);
        return;
      }
      if (onSetMessage && text.startsWith("SET ")) {
        onSetMessage(text);
      }
    });

    ws.addEventListener("error", (err) => {
      clearTimeout(timer);
      reject(err);
    });
  });
}

async function waitForGatewaySubscription() {
  const probeKey = "__BENCH_READY__";
  for (let attempt = 0; attempt < 40; attempt++) {
    let seen = false;
    const probeWs = await connectWsClient((msg) => {
      if (msg.startsWith(`SET ${probeKey} `)) {
        seen = true;
      }
    });
    const pub = net.createConnection({ host: "127.0.0.1", port: DB_PORT });
    await new Promise((res) => pub.once("connect", res));
    pub.write(`SET ${probeKey} 1\n`);
    pub.end();

    await new Promise((res) => setTimeout(res, 100));
    probeWs.close();
    if (seen) return;
  }
  throw new Error("Gateway did not complete SUBSCRIBE handshake in time");
}

function stopChild(child, timeoutMs = 3000) {
  if (!child || child.exitCode !== null || child.signalCode !== null) {
    return Promise.resolve();
  }
  return new Promise((resolve) => {
    const timer = setTimeout(() => {
      child.kill("SIGKILL");
      resolve();
    }, timeoutMs);
    child.once("exit", () => {
      clearTimeout(timer);
      resolve();
    });
    child.kill("SIGTERM");
  });
}

async function main() {
  if (!fs.existsSync(ENGINE_BIN)) {
    throw new Error(`Compiled engine missing at ${ENGINE_BIN}`);
  }

  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "swifttrack_bench_e2e_"));
  let engineProc = null;
  let gatewayProc = null;
  let pubSock = null;
  const clients = [];

  try {
    engineProc = spawn(ENGINE_BIN, [], {
      cwd: tmpDir,
      env: { ...process.env, PORT: String(DB_PORT) },
      stdio: "ignore",
    });
    await waitForTcp("127.0.0.1", DB_PORT);

    gatewayProc = spawn(process.execPath, [GATEWAY_SCRIPT], {
      cwd: ROOT_DIR,
      env: {
        ...process.env,
        DB_HOST: "127.0.0.1",
        DB_PORT: String(DB_PORT),
        WS_PORT: String(WS_PORT),
      },
      stdio: "ignore",
    });
    await waitForTcp("127.0.0.1", WS_PORT);
    await waitForGatewaySubscription();

    const targetDeliveries = PUBLISH_COUNT * CLIENT_COUNT;
    const sentTimestampsNs = new Map();
    const deliveryLatenciesMs = [];
    let resolvedDone = null;
    const allDelivered = new Promise((resolve) => {
      resolvedDone = resolve;
    });

    for (let c = 0; c < CLIENT_COUNT; c++) {
      const ws = await connectWsClient((msg) => {
        if (!msg.startsWith("SET FANOUT_")) return;
        const firstSpace = msg.indexOf(" ");
        const secondSpace = msg.indexOf(" ", firstSpace + 1);
        const key = msg.substring(firstSpace + 1, secondSpace);
        const sentNs = sentTimestampsNs.get(key);
        if (sentNs === undefined) return;
        const recvNs = process.hrtime.bigint();
        deliveryLatenciesMs.push(Number(recvNs - sentNs) / 1_000_000.0);
        if (deliveryLatenciesMs.length === targetDeliveries) {
          resolvedDone();
        }
      });
      clients.push(ws);
    }

    pubSock = net.createConnection({ host: "127.0.0.1", port: DB_PORT });
    await new Promise((res) => pubSock.once("connect", res));

    const wallStartNs = process.hrtime.bigint();
    for (let i = 0; i < PUBLISH_COUNT; i++) {
      const key = `FANOUT_${i}`;
      const nowNs = process.hrtime.bigint();
      sentTimestampsNs.set(key, nowNs);
      pubSock.write(`SET ${key} ${nowNs}\n`);
    }

    await Promise.race([
      allDelivered,
      new Promise((_, reject) =>
        setTimeout(
          () =>
            reject(
              new Error(
                `Fan-out timeout: received ${deliveryLatenciesMs.length}/${targetDeliveries}`
              )
            ),
          10000
        )
      ),
    ]);
    const wallEndNs = process.hrtime.bigint();
    const wallSeconds = Number(wallEndNs - wallStartNs) / 1_000_000_000.0;

    deliveryLatenciesMs.sort((a, b) => a - b);
    const fanoutRate = targetDeliveries / wallSeconds;
    const p50 = percentile(deliveryLatenciesMs, 50);
    const p95 = percentile(deliveryLatenciesMs, 95);
    const p99 = percentile(deliveryLatenciesMs, 99);

    // Measure 26th client SYNC initial hydration latency with >= 1000 cached keys
    const syncStartNs = process.hrtime.bigint();
    const syncResult = await new Promise((resolve, reject) => {
      const ws26 = new WebSocket(WS_URL);
      const t = setTimeout(() => reject(new Error("26th client SYNC timeout")), 5000);
      ws26.addEventListener("message", (event) => {
        const text = typeof event.data === "string" ? event.data : event.data.toString();
        if (text.startsWith("SYNC ")) {
          const syncDoneNs = process.hrtime.bigint();
          clearTimeout(t);
          const payload = JSON.parse(text.slice(5));
          const keyCount = Object.keys(payload).length;
          const bytes = Buffer.byteLength(text, "utf8");
          ws26.close();
          resolve({
            latencyMs: Number(syncDoneNs - syncStartNs) / 1_000_000.0,
            keyCount,
            bytes,
          });
        }
      });
      ws26.addEventListener("error", (err) => {
        clearTimeout(t);
        reject(err);
      });
    });

    console.log(
      `SwiftTrack E2E Fan-Out Benchmark (DB_PORT=${DB_PORT}, WS_PORT=${WS_PORT}, ` +
        `${PUBLISH_COUNT} SETs x ${CLIENT_COUNT} WS clients = ${targetDeliveries} deliveries)`
    );
    console.log(
      `E2E Fan-Out Throughput: ${fanoutRate.toFixed(1)} frames/sec (${(wallSeconds * 1000).toFixed(2)} ms total)`
    );
    console.log(
      `E2E Propagation Latency: p50=${p50.toFixed(3)}ms p95=${p95.toFixed(3)}ms p99=${p99.toFixed(3)}ms`
    );
    console.log(
      `SYNC Hydration (26th client): ${syncResult.latencyMs.toFixed(3)}ms ` +
        `(${syncResult.keyCount} cached keys, ${(syncResult.bytes / 1024).toFixed(1)} KB JSON)`
    );
  } finally {
    if (pubSock) pubSock.destroy();
    for (const ws of clients) {
      ws.close();
    }
    await stopChild(gatewayProc);
    await stopChild(engineProc);
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
