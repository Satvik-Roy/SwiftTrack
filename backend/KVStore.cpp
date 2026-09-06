#include "KVStore.h"
#include <fstream>
#include <iostream>
#include <sstream>

void KVStore::set(const std::string& key, const std::string& value) {
    std::lock_guard<std::mutex> lock(mtx);

    store[key] = value;

    // Append to the backup file
    std::ofstream backup_file("ledger.txt", std::ios::app);
    if (backup_file.is_open()) {
        backup_file << "SET " << key << " " << value << "\n";
        backup_file.close();
    }


    operation_count++;
        if (operation_count >= 100) {
            compact_log(); // Call the cleanup crew!
            operation_count = 0; // Reset the counter
        }
}

void KVStore::compact_log() {
    // 1. Create a temporary new file
    std::ofstream temp_file("ledger_temp.txt");

    // 2. Write the exact current state of the RAM whiteboard
    for (const auto& pair : store) {
        temp_file << "SET " << pair.first << " " << pair.second << "\n";
    }
    temp_file.close();

    // 3. Delete the old bulky file, rename the new tiny file.
    // (std::rename is an atomic OS operation, so it's perfectly safe!)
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

    // If the file doesn't exist yet (first time booting), just return silently
    if (!backup_file.is_open()) {
        return;
    }

    std::string line;
    int count = 0;

    // Read the file line by line
    while (std::getline(backup_file, line)) {
        std::istringstream iss(line);
        std::string command, key, value;

        iss >> command >> key >> value;

        // Only process valid SET commands
        if (command == "SET") {
            store[key] = value; // Put it straight into RAM (don't call set() or it writes a duplicate to the file!)
            count++;
        }
    }

    backup_file.close();
    std::cout << "Boot Sequence Complete: Loaded " << count << " records from disk.\n";
}

std::string KVStore::get_all() {
    // Lock the door! We are reading.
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
