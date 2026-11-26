#include <algorithm>
#include <cerrno>
#include <csignal>
#include <cstdlib>
#include <fcntl.h>
#include <iostream>
#include <netinet/in.h>
#include <poll.h>
#include <sstream>
#include <string>
#include <sys/socket.h>
#include <unistd.h>
#include <unordered_map>
#include <vector>
#include "KVStore.h"

namespace {
volatile sig_atomic_t g_running = 1;

void handle_signal(int) {
    g_running = 0;
}
} // namespace

// Convert File Descriptor flags to non-blocking
int set_nonblocking(int fd) {
    int flags = fcntl(fd, F_GETFL, 0);
    if (flags == -1) return -1;
    return fcntl(fd, F_SETFL, flags | O_NONBLOCK);
}

void process_command(const std::string& message, int client_fd, KVStore& engine, std::vector<int>& subscribers) {
    size_t first_space = message.find(' ');

    if (first_space == std::string::npos) {
        if (message == "GET_ALL") {
            std::string result = engine.get_all() + "\n";
            // MSG_NOSIGNAL prevents Linux SIGPIPE termination on broken network pipes
            send(client_fd, result.c_str(), result.length(), MSG_NOSIGNAL);
        }
        else if (message == "FLUSH") {
            engine.flush_all();
            std::string result = "RESET\n";
            send(client_fd, result.c_str(), result.length(), MSG_NOSIGNAL);

            // Broadcast RESET down all active firehoses
            for (auto it = subscribers.begin(); it != subscribers.end();) {
                int bytes_sent = send(*it, result.c_str(), result.length(), MSG_NOSIGNAL);
                if (bytes_sent == -1 && (errno == EPIPE || errno == ECONNRESET)) {
                    close(*it);
                    it = subscribers.erase(it);
                } else {
                    ++it;
                }
            }
            std::cout << "🔥 [SYS] Ledger truncated. Memory wiped. System flushed." << std::endl;
        }
        else if (message == "SUBSCRIBE") {
            // Register socket for push events
            if (std::find(subscribers.begin(), subscribers.end(), client_fd) == subscribers.end()) {
                subscribers.push_back(client_fd);
            }
            send(client_fd, "OK\n", 3, MSG_NOSIGNAL);
            std::cout << "📡 [PUB/SUB] Client " << client_fd << " registered to live data hose." << std::endl;
        }
        return;
    }

    std::string command = message.substr(0, first_space);

    if (command == "SET") {
        // String split based on exact offsets ensures trailing JSON objects with spaces do not break
        size_t second_space = message.find(' ', first_space + 1);
        if (second_space != std::string::npos) {
            std::string key = message.substr(first_space + 1, second_space - first_space - 1);
            std::string value = message.substr(second_space + 1);

            // 1. Commit the physics state to memory and thread offload for disk writes
            engine.set(key, value);
            send(client_fd, "OK\n", 3, MSG_NOSIGNAL);

            // 2. Telemetry Fan-out (The Pub/Sub Broadcast)
            std::string pub_msg = "SET " + key + " " + value + "\n";
            for (int sub_fd : subscribers) {
                // Sent non-blocking. If a subscriber is frozen and OS buffer fills up,
                // send() returns -1 enabling backpressure drops (Rule #2). It won't freeze the DB.
                send(sub_fd, pub_msg.c_str(), pub_msg.length(), MSG_NOSIGNAL);
            }
        }
    }
    else if (command == "GET") {
        std::string key = message.substr(first_space + 1);
        std::string result = engine.get(key) + "\n";
        send(client_fd, result.c_str(), result.length(), MSG_NOSIGNAL);
    }
}

int main() {
    struct sigaction sa{};
    sa.sa_handler = handle_signal;
    sigemptyset(&sa.sa_mask);
    sa.sa_flags = 0;
    sigaction(SIGINT, &sa, nullptr);
    sigaction(SIGTERM, &sa, nullptr);
    std::signal(SIGPIPE, SIG_IGN);

    int port = 8080;
    if (const char* env_port = std::getenv("PORT"); env_port != nullptr && env_port[0] != '\0') {
        try {
            int parsed = std::stoi(env_port);
            if (parsed > 0 && parsed <= 65535) {
                port = parsed;
            }
        } catch (...) {
            std::cerr << "WARNING: Invalid PORT '" << env_port << "', falling back to 8080" << std::endl;
        }
    }

    KVStore engine;
    engine.load_from_disk();

    int server_fd = socket(AF_INET, SOCK_STREAM, 0);
    if (server_fd < 0) {
        std::cerr << "ERROR: Could not create socket!" << std::endl;
        return 1;
    }

    // Prevents "Port already in use" errors on rapid restarts during TIME_WAIT
    int opt = 1;
    if (setsockopt(server_fd, SOL_SOCKET, SO_REUSEADDR, &opt, sizeof(opt)) < 0) {
        std::cerr << "WARNING: setsockopt(SO_REUSEADDR) failed" << std::endl;
    }
    set_nonblocking(server_fd);

    struct sockaddr_in address{};
    address.sin_family = AF_INET;
    address.sin_addr.s_addr = INADDR_ANY;
    address.sin_port = htons(static_cast<uint16_t>(port));

    if (bind(server_fd, (struct sockaddr*)&address, sizeof(address)) < 0) {
        std::cerr << "ERROR: Port " << port << " is blocked or in use!" << std::endl;
        close(server_fd);
        return 1;
    }

    if (listen(server_fd, 100) < 0) {
        std::cerr << "ERROR: Listen failed!" << std::endl;
        close(server_fd);
        return 1;
    }

    std::cout << "Engine is listening on Port " << port << " (Poll Event Loop Mode with Pub/Sub)..." << std::endl;

    std::vector<struct pollfd> pollfds;
    pollfds.push_back({server_fd, POLLIN, 0});

    // TCP streams often fragment data midway; track independent buffers per connection
    std::unordered_map<int, std::string> client_buffers;

    // Pub/Sub Broadcast List
    std::vector<int> subscribers;

    while (g_running) {
        int ret = poll(pollfds.data(), pollfds.size(), 500);
        if (ret < 0) {
            if (errno == EINTR) {
                continue;
            }
            std::cerr << "Poll error" << std::endl;
            break;
        }
        if (ret == 0) {
            continue;
        }

        for (size_t i = 0; i < pollfds.size();) {
            if (pollfds[i].revents & POLLIN) {
                if (pollfds[i].fd == server_fd) {
                    struct sockaddr_in client_addr{};
                    socklen_t client_len = sizeof(client_addr);
                    int client_fd = accept(server_fd, (struct sockaddr*)&client_addr, &client_len);
                    if (client_fd >= 0) {
                        set_nonblocking(client_fd);
                        pollfds.push_back({client_fd, POLLIN, 0});
                        client_buffers[client_fd] = "";
                    }
                    i++;
                } else {
                    int client_fd = pollfds[i].fd;
                    char buffer[4096];
                    ssize_t bytes_read = read(client_fd, buffer, sizeof(buffer));

                    // Housekeeping & Disconnection Cleanup
                    if (bytes_read <= 0) {
                        close(client_fd);
                        client_buffers.erase(client_fd);
                        subscribers.erase(std::remove(subscribers.begin(), subscribers.end(), client_fd), subscribers.end());
                        pollfds.erase(pollfds.begin() + static_cast<std::ptrdiff_t>(i));
                        continue;
                    } else {
                        client_buffers[client_fd].append(buffer, static_cast<size_t>(bytes_read));

                        size_t pos;
                        while ((pos = client_buffers[client_fd].find('\n')) != std::string::npos) {
                            std::string command_line = client_buffers[client_fd].substr(0, pos);
                            client_buffers[client_fd].erase(0, pos + 1);

                            if (!command_line.empty() && command_line.back() == '\r') {
                                command_line.pop_back();
                            }

                            if (!command_line.empty()) {
                                process_command(command_line, client_fd, engine, subscribers);
                            }
                        }
                        i++;
                    }
                }
            } else if (pollfds[i].revents & (POLLERR | POLLHUP | POLLNVAL)) {
                close(pollfds[i].fd);
                client_buffers.erase(pollfds[i].fd);
                subscribers.erase(std::remove(subscribers.begin(), subscribers.end(), pollfds[i].fd), subscribers.end());
                pollfds.erase(pollfds.begin() + static_cast<std::ptrdiff_t>(i));
            } else {
                i++;
            }
        }
    }

    std::cout << "\n🛑 [SYS] Shutting down C++ engine gracefully and draining WAL..." << std::endl;
    for (const auto& pfd : pollfds) {
        close(pfd.fd);
    }
    return 0;
}
