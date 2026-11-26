const net = require("net");
const WebSocket = require("ws");

const TCP_PORT = 8080; 
const WS_PORT = 3000; 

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
    client.connect(TCP_PORT, "127.0.0.1", () => {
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

function connectToDatabase() {
  console.log("🔌 Connecting to C++ Pub/Sub Broker...");
  
  primaryEngineConnection = net.createConnection({ port: TCP_PORT, host: "127.0.0.1" }, () => {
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
    console.log("⚠️ Connection to DB lost. Attempting auto-reconnect in 2 seconds...");
    setTimeout(connectToDatabase, 2000);
  });

  primaryEngineConnection.on("error", (err) => {
    // ETIMEDOUT / ECONNREFUSED handled aggressively by the 'close' event auto-reconnect loop above.
  });
}

// Spark up the engine link!
connectToDatabase();
