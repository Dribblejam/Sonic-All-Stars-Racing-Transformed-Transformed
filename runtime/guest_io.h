// File descriptors, pipes and the guest file system view, shared between guest_io.cpp (POSIX/stdio
// imports) and android/ndk.cpp (ALooper polls pipe fds).
#pragma once

#include <condition_variable>
#include <cstdint>
#include <mutex>
#include <string>

namespace guest {

// One process-wide "something became readable" signal: pipe writes and input events notify it, and
// ALooper_pollAll waits on it.
std::mutex& io_event_mutex();
std::condition_variable& io_event_cv();
void io_notify();  // call without holding io_event_mutex

bool io_fd_readable(int fd);  // pipe read end with data (or closed writer); false for unknown fds

// Guest path -> host path. Returns false (and an errno) if the path is not accessible.
// `write` asks for write access: the owner's originals are never writable.
bool vfs_resolve(const std::string& guest_path, bool write, std::string* host_path, uint32_t* err);

// dlsym() on the fake libandroid.so etc.: guest address of a host implementation, 0 if unknown
uint32_t ndk_dlsym(const std::string& name);

}  // namespace guest
