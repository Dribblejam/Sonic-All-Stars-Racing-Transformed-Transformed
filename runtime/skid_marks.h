#pragma once
namespace guest::skidmarks {
bool drawing();  // this thread is drawing them now (gles_host.cpp: their opacity)
void install();  // tyre marks on the road, as on the PC (skid_marks.cpp)
}
