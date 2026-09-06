#pragma once
#include <string>
#include <unordered_map>
#include <mutex>

class KVStore {
private:
    std::unordered_map<std::string, std::string> store;
    std::mutex mtx;
    int operation_count = 0;

    void compact_log();

public:
    void set(const std::string& key, const std::string& value);
    void load_from_disk();
    std::string get(const std::string& key);
    std::string get_all();
};
