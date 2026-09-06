const net = require("net"); // Built-in Node tool for TCP (Talking to C++)
const WebSocket = require("ws"); // The library we just installed (Talking to the Web)

const TCP_PORT = 8080; // The C++ Engine
const WS_PORT = 3000; // The Web Browser Port

// 1. Put on Headset 2: Open the Web Server
const wss = new WebSocket.Server({ port: WS_PORT });
console.log(
  `🚀 Node.js Gateway running! WebSocket listening on Port ${WS_PORT}`,
);

// Listen for a web browser connecting to the socket
wss.on("connection", (ws) => {
  // When this specific browser sends us a message (like your map click)...
  ws.on("message", (message) => {
    const command = message.toString();
    console.log(`[Dispatch] Forwarding command to Engine: ${command}`);

    // Open a quick line to C++, drop the message in, and hang up
    const client = new net.Socket();
    client.connect(TCP_PORT, "127.0.0.1", () => {
      client.write(command);
      client.end();
    });
  });
});

// 2. The Interrogator Function
function fetchAndBroadcast() {
  const client = new net.Socket();

  // Put on Headset 1: Call the C++ Engine
  client.connect(TCP_PORT, "127.0.0.1", () => {
    client.write("GET_ALL\n"); // Send our new magic command
  });

  // When C++ replies with the massive string of coordinates...
  client.on("data", (data) => {
    const snapshot = data.toString().trim();

    // Broadcast that snapshot to EVERY connected web browser!
    wss.clients.forEach((browser) => {
      if (browser.readyState === WebSocket.OPEN) {
        browser.send(snapshot);
      }
    });

    // Hang up the phone so the C++ worker can go help someone else
    client.destroy();
  });

  client.on("error", (err) => {
    // Shh... fail silently if the C++ server is rebooting
  });
}

// 3. The Heartbeat: Run the interrogator exactly twice a second
setInterval(fetchAndBroadcast, 500);
