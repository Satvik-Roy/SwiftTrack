#pragma once
#include <string>
#include <unordered_map>
#include <mutex>
#include <thread>
#include <queue>
#include <condition_variable>

struct WriteOperation {
    std::string key;
    std::string value;
};

class KVStore {
private:
    std::unordered_map<std::string, std::string> store;
    std::mutex mtx; 

    std::queue<WriteOperation> wal_queue;
    std::mutex queue_mtx;
    std::condition_variable queue_cv;
    std::thread disk_flusher_thread;
    bool stop_flusher;
    int operation_count;

    void compact_log();
    void disk_flusher();

public:
    KVStore();
    ~KVStore();
    void set(const std::string& key, const std::string& value);
    void load_from_disk();
    std::string get(const std::string& key);
    std::string get_all();
    void flush_all();
};