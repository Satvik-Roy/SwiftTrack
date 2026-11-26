#pragma once
#include <atomic>
#include <condition_variable>
#include <mutex>
#include <queue>
#include <string>
#include <thread>
#include <unordered_map>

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

    std::mutex disk_mtx;
    std::thread disk_flusher_thread;
    std::atomic<bool> stop_flag;
    int operation_count;

    void compact_log_locked();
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
