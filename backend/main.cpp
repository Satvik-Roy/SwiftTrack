#include <iostream>
#include <string>
#include <sstream>
#include <sys/socket.h>
#include <netinet/in.h>
#include <unistd.h>
#include <poll.h>
#include <vector>
#include <unordered_map>
#include <fcntl.h>
#include "KVStore.h"

// Convert File Descriptor flags to non-blocking
int set_nonblocking(int fd) {
    int flags = fcntl(fd, F_GETFL, 0);
    if (flags == -1) return -1;
    return fcntl(fd, F_SETFL, flags | O_NONBLOCK);
}


void process_command(const std::string& message, int client_fd, KVStore& engine) {
    size_t first_space = message.find(" ");
    
    if (first_space == std::string::npos) {
        if (message == "GET_ALL") {
            std::string result = engine.get_all() + "\n";
            send(client_fd, result.c_str(), result.length(), 0);
        }
        return;
    }

    std::string command = message.substr(0, first_space);

    if (command == "SET") {
        // String split based on exact offsets ensures trailing JSON objects with spaces do not break
        size_t second_space = message.find(" ", first_space + 1);
        if (second_space != std::string::npos) {
            std::string key = message.substr(first_space + 1, second_space - first_space - 1);
            std::string value = message.substr(second_space + 1);
            
            engine.set(key, value);
            send(client_fd, "OK\n", 3, 0);
        }
    }
    else if (command == "GET") {
        std::string key = message.substr(first_space + 1);
        std::string result = engine.get(key) + "\n";
        send(client_fd, result.c_str(), result.length(), 0);
    }
}


int main() {
    KVStore engine;
    engine.load_from_disk();

    int server_fd = socket(AF_INET, SOCK_STREAM, 0);
    if (server_fd < 0) {
        std::cerr << "ERROR: Could not create socket!\n";
        return 1;
    }

    // Prevents the annoying "Port already in use" error when restarting
    int opt = 1;
    setsockopt(server_fd, SOL_SOCKET, SO_REUSEADDR, &opt, sizeof(opt));
    set_nonblocking(server_fd);

    struct sockaddr_in address;
    address.sin_family = AF_INET;
    address.sin_addr.s_addr = INADDR_ANY;
    address.sin_port = htons(8080);

    if (bind(server_fd, (struct sockaddr *)&address, sizeof(address)) < 0) {
        std::cerr << "ERROR: Port 8080 is blocked or in use!\n";
        return 1;
    }

    if (listen(server_fd, 100) < 0) {
        std::cerr << "ERROR: Listen failed!\n";
        return 1;
    }

    std::cout << "Engine is listening on Port 8080 (Epoll/Poll Event Loop Mode)...\n";

    std::vector<struct pollfd> pollfds;
    pollfds.push_back({server_fd, POLLIN, 0});
    
    // TCP streams often fragment data midway; we track independent buffers per connection!
    std::unordered_map<int, std::string> client_buffers;

    while (true) {
        int ret = poll(pollfds.data(), pollfds.size(), -1);
        if (ret < 0) {
            std::cerr << "Poll error\n";
            break;
        }

        for (size_t i = 0; i < pollfds.size(); ) {
            if (pollfds[i].revents & POLLIN) {
                if (pollfds[i].fd == server_fd) {
                    struct sockaddr_in client_addr;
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

                    if (bytes_read <= 0) {
                        close(client_fd);
                        client_buffers.erase(client_fd);
                        pollfds.erase(pollfds.begin() + i);
                        continue; 
                    } else {
                        client_buffers[client_fd].append(buffer, bytes_read);
                        
                        size_t pos;
                        // Execute loop constantly resolving delimiter strings mapping chunks sequentially
                        while ((pos = client_buffers[client_fd].find('\n')) != std::string::npos) {
                            std::string command_line = client_buffers[client_fd].substr(0, pos);
                            client_buffers[client_fd].erase(0, pos + 1);
                            
                            if (!command_line.empty() && command_line.back() == '\r') {
                                command_line.pop_back();
                            }
                            
                            if (!command_line.empty()) {
                                process_command(command_line, client_fd, engine);
                            }
                        }
                        i++; // Shift to evaluating ensuing polling index
                    }
                }
            } else if (pollfds[i].revents & (POLLERR | POLLHUP | POLLNVAL)) {
                close(pollfds[i].fd);
                client_buffers.erase(pollfds[i].fd);
                pollfds.erase(pollfds.begin() + i);
            } else {
                i++;
            }
        }
    }

    return 0;
}