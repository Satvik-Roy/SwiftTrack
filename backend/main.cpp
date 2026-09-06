#include <iostream>
#include <string>
#include <sstream>      // For the new String Stream Parser
#include <sys/socket.h>
#include <netinet/in.h>
#include <unistd.h>
#include <thread>
#include "KVStore.h"    // Plug in our separate database file


// The Worker Thread Function
void handle_client(int client_socket, KVStore& engine) {
    char buffer[1024] = {0};
    read(client_socket, buffer, 1024);

    std::string message(buffer);
    message.erase(message.find_last_not_of(" \n\r\t") + 1);

    std::istringstream iss(message);
    std::string command, key, value;
    iss >> command;

    if (command == "SET") {
        iss >> key >> value;
        engine.set(key, value);
        std::cout << "Executed -> SET [" << key << "] to [" << value << "]\n";
        send(client_socket, "OK\n", 3, 0);
    }
    else if (command == "GET") {
        iss >> key;
        std::string result = engine.get(key) + "\n";
        std::cout << "Executed -> GET [" << key << "]\n";
        send(client_socket, result.c_str(), result.length(), 0);
    }

    else if (command == "GET_ALL") {
            std::string result = engine.get_all() + "\n";
            send(client_socket, result.c_str(), result.length(), 0);
        }

    close(client_socket);
}


int main() {
    KVStore engine;
    // 0. Rebuild the whiteboard from disk before opening the network doors
    engine.load_from_disk();

    int server_fd = socket(AF_INET, SOCK_STREAM, 0);
    if (server_fd < 0) {
        std::cerr << "ERROR: Could not create socket!\n";
        return 1;
    }

    // Prevents the annoying "Port already in use" error when restarting
    int opt = 1;
    setsockopt(server_fd, SOL_SOCKET, SO_REUSEADDR, &opt, sizeof(opt));

    struct sockaddr_in address;
    address.sin_family = AF_INET;
    address.sin_addr.s_addr = INADDR_ANY;
    address.sin_port = htons(8080);

    // ERROR HANDLING: Check if bind actually succeeds
    if (bind(server_fd, (struct sockaddr *)&address, sizeof(address)) < 0) {
        std::cerr << "ERROR: Port 8080 is blocked or in use!\n";
        return 1;
    }

    if (listen(server_fd, 3) < 0) {
        std::cerr << "ERROR: Listen failed!\n";
        return 1;
    }

    std::cout << "Engine is listening on Port 8080...\n";

    while (true) {
            int addrlen = sizeof(address);
            int client_socket = accept(server_fd, (struct sockaddr *)&address, (socklen_t*)&addrlen);

            // 🚀 THE UPGRADE: Spawn a brand new thread for every single connection
            std::thread worker(handle_client, client_socket, std::ref(engine));

            // "Detach" tells the main program to stop waiting for this thread and immediately go answer the door again
            worker.detach();
        }

    return 0;
}
