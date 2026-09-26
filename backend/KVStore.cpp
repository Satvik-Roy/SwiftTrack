#include "KVStore.h"
#include <fstream>
#include <iostream>
#include <sstream>

KVStore::KVStore() : stop_flusher(false), operation_count(0) {
    disk_flusher_thread = std::thread(&KVStore::disk_flusher, this);
}

KVStore::~KVStore() {
    {
        std::lock_guard<std::mutex> lock(queue_mtx);
        stop_flusher = true;
    }
    queue_cv.notify_all();
    if (disk_flusher_thread.joinable()) {
        disk_flusher_thread.join();
    }
}

void KVStore::disk_flusher() {
    while (true) {
        std::unique_lock<std::mutex> lock(queue_mtx);
        queue_cv.wait(lock, [this] { return stop_flusher || !wal_queue.empty(); });

        if (stop_flusher && wal_queue.empty()) {
            break;
        }

        WriteOperation op = wal_queue.front();
        wal_queue.pop();
        lock.unlock(); 

        std::ofstream backup_file("ledger.txt", std::ios::app);
        if (backup_file.is_open()) {
            backup_file << "SET " << op.key << " " << op.value << "\n";
            backup_file.close();
        }

        operation_count++;
        if (operation_count >= 100) {
            compact_log(); 
            operation_count = 0; 
        }
    }
}

void KVStore::set(const std::string& key, const std::string& value) {
    {
        std::lock_guard<std::mutex> lock(mtx);
        store[key] = value;
    }

    {
        std::lock_guard<std::mutex> lock(queue_mtx);
        wal_queue.push({key, value});
    }
    queue_cv.notify_one();
}

void KVStore::compact_log() {
    std::ofstream temp_file("ledger_temp.txt");

    // Copy RAM state quickly to avoid blocking disk I/O on the main database mtx
    std::unordered_map<std::string, std::string> snapshot;
    {
        std::lock_guard<std::mutex> lock(mtx);
        snapshot = store;
    }

    for (const auto& pair : snapshot) {
        temp_file << "SET " << pair.first << " " << pair.second << "\n";
    }
    temp_file.close();

    std::rename("ledger_temp.txt", "ledger.txt");
    std::cout << "🧹 [SYSTEM] Log compacted. State saved.\n";
}

std::string KVStore::get(const std::string& key) {
    std::lock_guard<std::mutex> lock(mtx);
    if (store.find(key) != store.end()) {
        return store[key];
    }
    return "NOT_FOUND";
}

void KVStore::load_from_disk() {
    std::ifstream backup_file("ledger.txt");

    if (!backup_file.is_open()) {
        return;
    }

    std::string line;
    int count = 0;

    // Use delimiter splitting to support JSON values identically to main.cpp parser
    while (std::getline(backup_file, line)) {
        size_t first_space = line.find(" ");
        if (first_space != std::string::npos) {
            std::string command = line.substr(0, first_space);
            if (command == "SET") {
                size_t second_space = line.find(" ", first_space + 1);
                if (second_space != std::string::npos) {
                    std::string key = line.substr(first_space + 1, second_space - first_space - 1);
                    std::string value = line.substr(second_space + 1);
                    store[key] = value;
                    count++;
                }
            }
        }
    }

    backup_file.close();
    std::cout << "Boot Sequence Complete: Loaded " << count << " records from disk.\n";
}

std::string KVStore::get_all() {
    std::lock_guard<std::mutex> lock(mtx);
    std::string result = "";
    for (const auto& pair : store) {
        result += pair.first + " " + pair.second + "|";
    }
    if (!result.empty()) {
        result.pop_back();
    }
    return result;
}
void KVStore::flush_all() {
    {
        std::lock_guard<std::mutex> lock(mtx);
        store.clear();
    }
    
    // Clear out the wal queue so pending disk writes are discarded
    {
        std::lock_guard<std::mutex> lock(queue_mtx);
        std::queue<WriteOperation> empty;
        std::swap(wal_queue, empty);
    }
    
    // Truncate the file
    std::ofstream backup_file("ledger.txt", std::ios::trunc | std::ios::out);
    backup_file.close();
}
