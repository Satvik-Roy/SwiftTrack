import random
import socket
import threading

# The target C++ Engine
HOST = "127.0.0.1"
PORT = 8080


def simulate_rider(rider_id):
    """This function acts as a single rider rapidly sending 5 updates."""
    for i in range(5):
        try:
            # Generate fake coordinates moving slightly around Patna
            lat = 25.61 + (random.random() * 0.05)
            lon = 85.14 + (random.random() * 0.05)
            message = f"SET R-{rider_id} {lat:.4f},{lon:.4f}\n"

            # 1. Open socket 2. Connect 3. Send 4. Close
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.connect((HOST, PORT))
            s.sendall(message.encode())
            s.recv(1024)  # Wait for "OK"
            s.close()

        except ConnectionRefusedError:
            print(f"❌ Rider {rider_id} dropped! Server crashed or is unresponsive.")
            break


print("🌊 Opening the Firehose...")

threads = []
# Spawn 50 concurrent riders
for i in range(1, 51):
    t = threading.Thread(target=simulate_rider, args=(i,))
    threads.append(t)
    t.start()  # This fires them all off at the exact same time

# Wait for the dust to settle
for t in threads:
    t.join()

print("🛑 Firehose complete. Check the C++ server and ledger.txt!")
