#include "KVStore.h"
#include <cstdio>
#include <fstream>
#include <iostream>

KVStore::KVStore() : stop_flag(false), operation_count(0) {
    disk_flusher_thread = std::thread(&KVStore::disk_flusher, this);
}

KVStore::~KVStore() {
    {
        std::lock_guard<std::mutex> lock(queue_mtx);
        stop_flag.store(true);
    }
    queue_cv.notify_all();
    if (disk_flusher_thread.joinable()) {
        disk_flusher_thread.join();
    }
}

void KVStore::disk_flusher() {
    while (true) {
        std::unique_lock<std::mutex> lock(queue_mtx);
        queue_cv.wait(lock, [this] { return stop_flag.load() || !wal_queue.empty(); });

        if (stop_flag.load() && wal_queue.empty()) {
            break;
        }

        WriteOperation op = wal_queue.front();
        wal_queue.pop();
        lock.unlock();

        std::lock_guard<std::mutex> disk_lock(disk_mtx);
        std::ofstream backup_file("ledger.txt", std::ios::app);
        if (backup_file.is_open()) {
            backup_file << "SET " << op.key << " " << op.value << "\n";
            backup_file.close();
        }

        operation_count++;
        if (operation_count >= 100) {
            compact_log_locked();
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
    std::lock_guard<std::mutex> disk_lock(disk_mtx);
    compact_log_locked();
}

void KVStore::compact_log_locked() {
    std::ofstream temp_file("ledger_temp.txt");
    if (!temp_file.is_open()) {
        return;
    }

    // Copy RAM state quickly to avoid holding mtx across disk writes
    std::unordered_map<std::string, std::string> snapshot;
    {
        std::lock_guard<std::mutex> lock(mtx);
        snapshot = store;
    }

    for (const auto& pair : snapshot) {
        temp_file << "SET " << pair.first << " " << pair.second << "\n";
    }
    temp_file.close();

    if (std::rename("ledger_temp.txt", "ledger.txt") != 0) {
        std::cerr << "[KVSTORE ERROR] Failed to rename compacted ledger.\n";
    } else {
        std::cout << "🧹 [SYSTEM] Log compacted. State saved.\n";
    }
}

std::string KVStore::get(const std::string& key) {
    std::lock_guard<std::mutex> lock(mtx);
    auto it = store.find(key);
    if (it != store.end()) {
        return it->second;
    }
    return "NOT_FOUND";
}

void KVStore::load_from_disk() {
    std::lock_guard<std::mutex> disk_lock(disk_mtx);
    std::ifstream backup_file("ledger.txt");

    if (!backup_file.is_open()) {
        return;
    }

    std::unordered_map<std::string, std::string> loaded;
    std::string line;
    int count = 0;

    // Use delimiter splitting to support JSON values identically to main.cpp parser
    while (std::getline(backup_file, line)) {
        size_t first_space = line.find(' ');
        if (first_space != std::string::npos) {
            std::string command = line.substr(0, first_space);
            if (command == "SET") {
                size_t second_space = line.find(' ', first_space + 1);
                if (second_space != std::string::npos) {
                    std::string key = line.substr(first_space + 1, second_space - first_space - 1);
                    std::string value = line.substr(second_space + 1);
                    loaded[key] = value;
                    count++;
                }
            }
        }
    }
    backup_file.close();

    {
        std::lock_guard<std::mutex> lock(mtx);
        store = std::move(loaded);
    }

    std::cout << "Boot Sequence Complete: Loaded " << count << " records from disk.\n";
}

std::string KVStore::get_all() {
    std::lock_guard<std::mutex> lock(mtx);
    std::string result;
    for (const auto& pair : store) {
        result += pair.first + " " + pair.second + "|";
    }
    if (!result.empty()) {
        result.pop_back();
    }
    return result;
}

void KVStore::flush_all() {
    // Lock order: disk_mtx -> mtx -> queue_mtx (prevents compact_log overwrite or deadlock)
    std::lock_guard<std::mutex> disk_lock(disk_mtx);

    {
        std::lock_guard<std::mutex> lock(mtx);
        store.clear();
    }

    {
        std::lock_guard<std::mutex> lock(queue_mtx);
        std::queue<WriteOperation> empty;
        std::swap(wal_queue, empty);
    }

    operation_count = 0;

    std::ofstream backup_file("ledger.txt", std::ios::trunc | std::ios::out);
    backup_file.close();
    std::remove("ledger_temp.txt");
}
