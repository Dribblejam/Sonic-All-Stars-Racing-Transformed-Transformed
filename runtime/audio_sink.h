// Host audio output for the OpenSL ES shim (opensl.cpp). The platform layer provides a factory; without
// one, the shim paces buffers with a timer and produces no sound (headless runs, tests).
#pragma once

#include <cstdint>
#include <memory>
#include <string>

namespace guest {

struct AudioSinkStats {
    uint64_t frames_written = 0;
    uint64_t underruns = 0;      // times the device had nothing left to play while the game was running
    double device_buffer_ms = 0; // size of the host device buffer
    double stream_latency_ms = 0;  // host-reported stream latency (0 if unknown)
    double mean_queued_ms = 0;     // average audio already in the device buffer at each write
};

class AudioSink {
public:
    virtual ~AudioSink() = default;
    // Queue interleaved PCM (format given at creation). Blocks until the device buffer has room, so the
    // caller runs at the device's pace. Returns false if the device failed.
    virtual bool write(const void* pcm, uint32_t frames) = 0;
    virtual AudioSinkStats stats() const = 0;
};

// Creates a sink on the calling thread (the audio thread); nullptr + *err on failure.
typedef std::unique_ptr<AudioSink> (*AudioSinkFactory)(int rate, int channels, int bits, std::string* err);
void set_audio_sink_factory(AudioSinkFactory f);

// Statistics of the game's audio output so far (for the front end's report).
struct AudioReport {
    bool host_output = false;
    int rate = 0, channels = 0, bits = 0, game_buffers = 0;
    uint64_t buffers_played = 0, game_buffer_frames = 0;
    double mean_game_queue = 0;  // average buffers waiting in the OpenSL queue when one is taken (incl. it)
    AudioSinkStats sink;
};
AudioReport audio_report();

}  // namespace guest
