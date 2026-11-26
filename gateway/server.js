const net = require("net");
const WebSocket = require("ws");

const DB_HOST = process.env.DB_HOST || "127.0.0.1";
const DB_PORT = Number(process.env.DB_PORT) || 8080;
const WS_PORT = Number(process.env.WS_PORT) || 3000;

const wss = new WebSocket.Server({ port: WS_PORT });
console.log(`🚀 Node.js Gateway running! WebSocket listening on Port ${WS_PORT}`);

// 1. Maintain local state cache for decoupled hydration!
let localStateCache = {};

// Web Browser Connect Logic
wss.on("connection", (ws) => {
  // 3. Instead of hitting C++, dump memory direct to the Web Browser!
  ws.send("SYNC " + JSON.stringify(localStateCache));

  ws.on("message", (message) => {
    const command = message.toString();
    console.log(`[Dispatch] Forwarding UI command to Engine: ${command}`);

    // Frontend clicks can still execute transient writes directly
    const client = new net.Socket();
    client.connect(DB_PORT, DB_HOST, () => {
      client.write(command + "\n");
      // Give it slightly more time to write before hang up
      setTimeout(() => client.end(), 100);
    });
    client.on("error", () => {});
  });
});

// ==========================================
// THE PUB/SUB TCP INTERROGATOR (Persistent)
// ==========================================
let primaryEngineConnection = null;
let telemetryBuffer = "";
let reconnectTimer = null;
let isShuttingDown = false;

function connectToDatabase() {
  if (isShuttingDown) return;
  console.log(`🔌 Connecting to C++ Pub/Sub Broker (${DB_HOST}:${DB_PORT})...`);

  primaryEngineConnection = net.createConnection({ port: DB_PORT, host: DB_HOST }, () => {
    console.log("✅ Broker connected! Subscribing to live telemetry hose...");
    primaryEngineConnection.write("SUBSCRIBE\n");
  });

  primaryEngineConnection.on("data", (data) => {
    telemetryBuffer += data.toString();

    // TCP Streaming often splices packets halfway through words
    // We only process strict arrays delimited cleanly by '\n'
    let newlineIndex;
    while ((newlineIndex = telemetryBuffer.indexOf("\n")) !== -1) {
      const completeCommand = telemetryBuffer.substring(0, newlineIndex).trim();
      telemetryBuffer = telemetryBuffer.substring(newlineIndex + 1);

      if (completeCommand && completeCommand !== "OK") {
        if (completeCommand === "RESET") {
          localStateCache = {};
          wss.clients.forEach((browser) => {
            if (browser.readyState === WebSocket.OPEN) {
              browser.send("RESET");
            }
          });
          continue;
        }

        // 2. Parse SET Commands into local Memory
        const parts = completeCommand.split(" ");
        if (parts[0] === "SET" && parts.length >= 3) {
          const key = parts[1];
          const value = parts.slice(2).join(" ");

          localStateCache[key] = value;

          // Fan out actual SET updates instantly
          wss.clients.forEach((browser) => {
            if (browser.readyState === WebSocket.OPEN) {
              browser.send(completeCommand);
            }
          });
        }
      }
    }
  });

  primaryEngineConnection.on("close", () => {
    if (isShuttingDown) return;
    console.log("⚠️ Connection to DB lost. Attempting auto-reconnect in 2 seconds...");
    reconnectTimer = setTimeout(connectToDatabase, 2000);
  });

  primaryEngineConnection.on("error", () => {
    // ETIMEDOUT / ECONNREFUSED handled aggressively by the 'close' event auto-reconnect loop above.
  });
}

function shutdown(signal) {
  if (isShuttingDown) return;
  isShuttingDown = true;
  console.log(`\n🛑 Received ${signal}. Closing Gateway WebSocket & TCP links...`);

  if (reconnectTimer) {
    clearTimeout(reconnectTimer);
    reconnectTimer = null;
  }

  if (primaryEngineConnection) {
    primaryEngineConnection.destroy();
    primaryEngineConnection = null;
  }

  wss.clients.forEach((client) => {
    client.terminate();
  });

  const forceTimer = setTimeout(() => process.exit(0), 1000);
  forceTimer.unref();

  wss.close(() => {
    process.exit(0);
  });
}

process.on("SIGINT", () => shutdown("SIGINT"));
process.on("SIGTERM", () => shutdown("SIGTERM"));

// Spark up the engine link!
connectToDatabase();
