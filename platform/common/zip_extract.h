// Extract one stored or deflated entry from a zip file (zip_extract.cpp); checks size and CRC-32.
#pragma once

#include <string>

namespace app {

bool zip_extract(const std::string& zip_path, const std::string& entry, const std::string& out_path, std::string* err);

}  // namespace app
