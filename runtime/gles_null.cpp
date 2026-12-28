// Headless EGL + GLES2 for M7: no pixels, but consistent answers. Object names are handed out,
// shaders always compile, programs always link, and active uniforms are taken from the `uniform`
// declarations in the shader sources, so the engine's uniform tables are built as on a device.
// Queries for state this file does not know abort loudly (add them when they appear).
// eglSwapBuffers counts frames and logs per-frame call statistics. gles_host.cpp is the real one.
#include "gl_bridge.h"

#include <atomic>
#include <cctype>
#include <cstring>
#include <map>
#include <mutex>
#include <set>
#include <string>
#include <vector>

#include "host_config.h"
#include "imports_internal.h"
#include "lifted_rt.h"

namespace guest {
namespace {

std::mutex G;
uint32_t g_next_name = 1;
std::map<uint32_t, std::string> g_shader_src;           // shader -> concatenated source
std::map<uint32_t, std::set<uint32_t>> g_attached;      // program -> shaders
struct Uniform {
    std::string name;
    uint32_t type, size;
};
std::map<uint32_t, std::vector<Uniform>> g_uniforms;    // program -> active uniforms (after link)
uint32_t g_program = 0, g_fbo = 0, g_rbo = 0, g_tex2d = 0, g_vbo = 0, g_ibo = 0;
int32_t g_viewport[4] = {0, 0, 0, 0};
std::map<uint32_t, uint32_t> g_strings;                 // glGetString name -> guest string
struct Stats {
    uint64_t draws = 0, clears = 0, tex_uploads = 0, tex_bytes = 0, buffer_uploads = 0, programs_linked = 0;
} g_frame;

uint32_t new_name() { return g_next_name++; }

uint32_t glsl_type(const std::string& t) {
    static const std::map<std::string, uint32_t> m = {
        {"float", 0x1406}, {"vec2", 0x8B50}, {"vec3", 0x8B51}, {"vec4", 0x8B52}, {"int", 0x1404},
        {"ivec2", 0x8B53}, {"ivec3", 0x8B54}, {"ivec4", 0x8B55}, {"bool", 0x8B56}, {"bvec2", 0x8B57},
        {"bvec3", 0x8B58}, {"bvec4", 0x8B59}, {"mat2", 0x8B5A}, {"mat3", 0x8B5B}, {"mat4", 0x8B5C},
        {"sampler2D", 0x8B5E}, {"samplerCube", 0x8B60}};
    auto it = m.find(t);
    return it == m.end() ? 0 : it->second;
}

std::string strip_comments(const std::string& s) {
    std::string out;
    for (size_t i = 0; i < s.size();) {
        if (s.compare(i, 2, "//") == 0) {
            while (i < s.size() && s[i] != '\n') ++i;
        } else if (s.compare(i, 2, "/*") == 0) {
            size_t e = s.find("*/", i + 2);
            i = e == std::string::npos ? s.size() : e + 2;
            out += ' ';
        } else {
            out += s[i++];
        }
    }
    return out;
}

// "uniform [precision] type name[N] {, name[N]} ;"
void parse_uniforms(const std::string& src, std::vector<Uniform>* out) {
    std::string s = strip_comments(src);
    std::vector<std::string> tok;
    for (size_t i = 0; i < s.size();) {
        if (std::isspace((unsigned char)s[i])) { ++i; continue; }
        if (std::isalnum((unsigned char)s[i]) || s[i] == '_') {
            size_t j = i;
            while (j < s.size() && (std::isalnum((unsigned char)s[j]) || s[j] == '_')) ++j;
            tok.push_back(s.substr(i, j - i));
            i = j;
        } else {
            tok.push_back(std::string(1, s[i++]));
        }
    }
    for (size_t i = 0; i < tok.size(); ++i) {
        if (tok[i] != "uniform") continue;
        size_t k = i + 1;
        if (k < tok.size() && (tok[k] == "lowp" || tok[k] == "mediump" || tok[k] == "highp")) ++k;
        if (k >= tok.size()) break;
        uint32_t type = glsl_type(tok[k++]);
        while (k < tok.size()) {
            std::string name = tok[k++];
            uint32_t size = 1;
            if (k + 2 < tok.size() && tok[k] == "[") {
                size = (uint32_t)std::strtoul(tok[k + 1].c_str(), nullptr, 0);
                k += 3;
            }
            bool dup = false;
            for (auto& u : *out) dup |= u.name == name;
            if (!dup && type) out->push_back({name, type, size ? size : 1});
            if (k < tok.size() && tok[k] == ",") { ++k; continue; }
            break;
        }
        i = k;
    }
}

const std::vector<Uniform>& uniforms_of(uint32_t program) {
    static const std::vector<Uniform> none;
    auto it = g_uniforms.find(program);
    return it == g_uniforms.end() ? none : it->second;
}

void gen_names(CPUState* c) {  // glGen*(n, GLuint* out)
    std::lock_guard<std::mutex> lk(G);
    for (uint32_t i = 0; i < c->r[0]; ++i) st32(c->r[1] + 4 * i, new_name());
}

[[noreturn]] void unknown(CPUState* c, const char* fn, uint32_t pname) {
    char buf[96];
    std::snprintf(buf, sizeof buf, "%s: pname 0x%04x not known to the null GL (add it)", fn, pname);
    import_fatal(c, buf);
}

bool get_int(uint32_t pname, std::vector<int32_t>* v) {
    const HostConfig& cfg = host_config();
    switch (pname) {
    case 0x0D33: case 0x84E8: case 0x851C: *v = {4096}; return true;  // max texture/renderbuffer/cube size
    case 0x0D3A: *v = {4096, 4096}; return true;                      // GL_MAX_VIEWPORT_DIMS
    case 0x0BA2:                                                       // GL_VIEWPORT
        if (!g_viewport[2]) *v = {0, 0, cfg.width, cfg.height};
        else *v = {g_viewport[0], g_viewport[1], g_viewport[2], g_viewport[3]};
        return true;
    case 0x8869: *v = {16}; return true;   // GL_MAX_VERTEX_ATTRIBS
    case 0x8DFB: *v = {256}; return true;  // GL_MAX_VERTEX_UNIFORM_VECTORS
    case 0x8DFC: *v = {15}; return true;   // GL_MAX_VARYING_VECTORS
    case 0x8DFD: *v = {224}; return true;  // GL_MAX_FRAGMENT_UNIFORM_VECTORS
    case 0x8B4D: *v = {32}; return true;   // GL_MAX_COMBINED_TEXTURE_IMAGE_UNITS
    case 0x8B4C: case 0x8872: *v = {16}; return true;  // vertex / fragment texture units
    case 0x86A2: *v = {1}; return true;    // GL_NUM_COMPRESSED_TEXTURE_FORMATS
    case 0x86A3: *v = {0x8D64}; return true;  // GL_COMPRESSED_TEXTURE_FORMATS: ETC1
    case 0x8CA6: *v = {(int32_t)g_fbo}; return true;
    case 0x8CA7: *v = {(int32_t)g_rbo}; return true;
    case 0x8069: *v = {(int32_t)g_tex2d}; return true;
    case 0x8894: *v = {(int32_t)g_vbo}; return true;
    case 0x8895: *v = {(int32_t)g_ibo}; return true;
    case 0x8B8D: *v = {(int32_t)g_program}; return true;
    case 0x0D52: case 0x0D53: case 0x0D54: case 0x0D55: *v = {8}; return true;  // R/G/B/A bits
    case 0x0D56: *v = {24}; return true;   // GL_DEPTH_BITS
    case 0x0D57: *v = {8}; return true;    // GL_STENCIL_BITS
    case 0x0D50: *v = {4}; return true;    // GL_SUBPIXEL_BITS
    case 0x80A8: case 0x80A9: *v = {0}; return true;  // sample buffers / samples
    case 0x8B9A: *v = {0x1401}; return true;  // implementation colour read type
    case 0x8B9B: *v = {0x1908}; return true;  // implementation colour read format
    }
    return false;
}

#define F(name) {#name, []([[maybe_unused]] CPUState* c) {
#define END }}
#define NOP(name) {#name, [](CPUState* c) { (void)c; }}

const ImportDef kGl[] = {
    // ---- EGL ----
    F(eglGetDisplay) c->r[0] = 1; END,
    F(eglInitialize) { if (c->r[1]) st32(c->r[1], 1); if (c->r[2]) st32(c->r[2], 4); c->r[0] = 1; } END,
    F(eglBindAPI) c->r[0] = 1; END,
    F(eglChooseConfig) {  // (dpy, attribs, configs, size, num)
        if (c->r[2] && c->r[3]) st32(c->r[2], 1);
        if (import_arg(c, 4)) st32(import_arg(c, 4), 1);
        c->r[0] = 1; } END,
    F(eglGetConfigAttrib) {  // (dpy, config, attribute, EGLint* value)
        uint32_t a = c->r[2], v;
        switch (a) {
        case 0x3020: v = 32; break;                                   // EGL_BUFFER_SIZE
        case 0x3021: case 0x3022: case 0x3023: case 0x3024: v = 8; break;  // A B G R
        case 0x3025: v = 24; break;                                   // EGL_DEPTH_SIZE
        case 0x3026: v = 8; break;                                    // EGL_STENCIL_SIZE
        case 0x3027: v = 0x3038; break;                               // EGL_CONFIG_CAVEAT = EGL_NONE
        case 0x3028: v = 1; break;                                    // EGL_CONFIG_ID
        case 0x3029: case 0x3031: case 0x3032: v = 0; break;          // level, samples, sample buffers
        case 0x302E: v = 1; break;                                    // EGL_NATIVE_VISUAL_ID: RGBA_8888
        case 0x3033: v = 4; break;                                    // EGL_SURFACE_TYPE: window
        case 0x3040: v = 4; break;                                    // EGL_RENDERABLE_TYPE: ES2
        default: unknown(c, "eglGetConfigAttrib", a);
        }
        st32(c->r[3], v);
        c->r[0] = 1; } END,
    F(eglCreateWindowSurface) c->r[0] = 2; END,
    F(eglCreateContext) c->r[0] = 3; END,
    F(eglMakeCurrent) c->r[0] = 1; END,
    F(eglDestroySurface) c->r[0] = 1; END,
    F(eglDestroyContext) c->r[0] = 1; END,
    F(eglGetError) c->r[0] = 0x3000; END,  // EGL_SUCCESS
    F(eglGetProcAddress) {
        host_log("[gl] eglGetProcAddress(" + guest_string(c->r[0]) + ") -> NULL\n");
        c->r[0] = 0; } END,
    F(eglSwapBuffers) {
        Stats s;
        {
            std::lock_guard<std::mutex> lk(G);
            s = g_frame;
            g_frame = Stats{};
        }
        uint64_t n = gl_frame_count() + 1;
        char buf[200];
        std::snprintf(buf, sizeof buf, "[gl] frame %llu: draws=%llu clears=%llu tex_uploads=%llu (%llu bytes) buffers=%llu links=%llu\n",
                      (unsigned long long)n, (unsigned long long)s.draws, (unsigned long long)s.clears,
                      (unsigned long long)s.tex_uploads, (unsigned long long)s.tex_bytes,
                      (unsigned long long)s.buffer_uploads, (unsigned long long)s.programs_linked);
        host_log(buf);
        gl_frame_presented();
        c->r[0] = 1; } END,

    // ---- strings and queries ----
    F(glGetString) {
        std::lock_guard<std::mutex> lk(G);
        uint32_t name = c->r[0];
        auto it = g_strings.find(name);
        if (it == g_strings.end()) {
            const char* s = name == 0x1F00 ? "SAART"
                          : name == 0x1F01 ? "SAART null GLES2 (headless)"
                          : name == 0x1F02 ? "OpenGL ES 2.0 SAART-null"
                          : name == 0x8B8C ? "OpenGL ES GLSL ES 1.00"
                          : name == 0x1F03 ? "GL_OES_compressed_ETC1_RGB8_texture GL_EXT_texture_format_BGRA8888 "
                                             "GL_OES_depth24 GL_OES_packed_depth_stencil GL_OES_rgb8_rgba8 "
                                             "GL_OES_element_index_uint"
                          : nullptr;
            if (!s) unknown(c, "glGetString", name);
            it = g_strings.emplace(name, guest_strdup(s)).first;
        }
        c->r[0] = it->second; } END,
    F(glGetIntegerv) {
        std::lock_guard<std::mutex> lk(G);
        std::vector<int32_t> v;
        if (!get_int(c->r[0], &v)) unknown(c, "glGetIntegerv", c->r[0]);
        for (size_t i = 0; i < v.size(); ++i) st32(c->r[1] + 4 * (uint32_t)i, (uint32_t)v[i]); } END,
    F(glGetFloatv) {
        std::vector<float> v;
        switch (c->r[0]) {
        case 0x84FF: v = {16.0f}; break;           // GL_MAX_TEXTURE_MAX_ANISOTROPY_EXT
        case 0x846D: v = {1.0f, 1024.0f}; break;   // GL_ALIASED_POINT_SIZE_RANGE
        case 0x846E: v = {1.0f, 1.0f}; break;      // GL_ALIASED_LINE_WIDTH_RANGE
        default: {
            std::lock_guard<std::mutex> lk(G);
            std::vector<int32_t> iv;
            if (!get_int(c->r[0], &iv)) unknown(c, "glGetFloatv", c->r[0]);
            for (int32_t x : iv) v.push_back((float)x);
        }
        }
        for (size_t i = 0; i < v.size(); ++i) st32(c->r[1] + 4 * (uint32_t)i, bits_f32(v[i])); } END,
    F(glCheckFramebufferStatus) c->r[0] = 0x8CD5; END,  // GL_FRAMEBUFFER_COMPLETE

    // ---- objects ----
    {"glGenBuffers", gen_names}, {"glGenTextures", gen_names}, {"glGenFramebuffers", gen_names},
    {"glGenRenderbuffers", gen_names},
    NOP(glDeleteBuffers), NOP(glDeleteTextures), NOP(glDeleteFramebuffers), NOP(glDeleteRenderbuffers),
    F(glBindBuffer) { std::lock_guard<std::mutex> lk(G); (c->r[0] == 0x8893 ? g_ibo : g_vbo) = c->r[1]; } END,
    F(glBindFramebuffer) { std::lock_guard<std::mutex> lk(G); g_fbo = c->r[1]; } END,
    F(glBindRenderbuffer) { std::lock_guard<std::mutex> lk(G); g_rbo = c->r[1]; } END,
    F(glBindTexture) { std::lock_guard<std::mutex> lk(G); if (c->r[0] == 0x0DE1) g_tex2d = c->r[1]; } END,
    F(glBufferData) { std::lock_guard<std::mutex> lk(G); ++g_frame.buffer_uploads; } END,
    F(glBufferSubData) { std::lock_guard<std::mutex> lk(G); ++g_frame.buffer_uploads; } END,
    F(glTexImage2D) { std::lock_guard<std::mutex> lk(G); ++g_frame.tex_uploads; g_frame.tex_bytes += (uint64_t)c->r[3] * import_arg(c, 4) * 4; } END,
    F(glCompressedTexImage2D) { std::lock_guard<std::mutex> lk(G); ++g_frame.tex_uploads; g_frame.tex_bytes += import_arg(c, 6); } END,
    NOP(glTexParameteri), NOP(glTexParameterfv), NOP(glFramebufferRenderbuffer), NOP(glFramebufferTexture2D),
    NOP(glRenderbufferStorage),

    // ---- shaders and programs ----
    F(glCreateShader) { std::lock_guard<std::mutex> lk(G); c->r[0] = new_name(); } END,
    F(glCreateProgram) { std::lock_guard<std::mutex> lk(G); c->r[0] = new_name(); } END,
    F(glShaderSource) {  // (shader, count, const char** strings, const GLint* lengths)
        std::lock_guard<std::mutex> lk(G);
        std::string src;
        for (uint32_t i = 0; i < c->r[1]; ++i) {
            uint32_t p = ld32(c->r[2] + 4 * i);
            int32_t len = c->r[3] ? (int32_t)ld32(c->r[3] + 4 * i) : -1;
            src += len < 0 ? guest_string(p) : std::string((const char*)g_guest_mem + p, (size_t)len);
        }
        g_shader_src[c->r[0]] = src; } END,
    NOP(glCompileShader), NOP(glReleaseShaderCompiler), NOP(glBindAttribLocation),
    F(glAttachShader) { std::lock_guard<std::mutex> lk(G); g_attached[c->r[0]].insert(c->r[1]); } END,
    F(glDetachShader) { std::lock_guard<std::mutex> lk(G); g_attached[c->r[0]].erase(c->r[1]); } END,
    F(glDeleteShader) { std::lock_guard<std::mutex> lk(G); g_shader_src.erase(c->r[0]); } END,
    F(glDeleteProgram) { std::lock_guard<std::mutex> lk(G); g_uniforms.erase(c->r[0]); g_attached.erase(c->r[0]); } END,
    F(glLinkProgram) {
        std::lock_guard<std::mutex> lk(G);
        std::vector<Uniform> u;
        for (uint32_t s : g_attached[c->r[0]]) parse_uniforms(g_shader_src[s], &u);
        g_uniforms[c->r[0]] = u;
        ++g_frame.programs_linked; } END,
    F(glGetShaderiv) {  // (shader, pname, GLint*)
        uint32_t v;
        switch (c->r[1]) {
        case 0x8B81: v = 1; break;  // GL_COMPILE_STATUS
        case 0x8B84: v = 0; break;  // GL_INFO_LOG_LENGTH
        case 0x8B4F: v = 0; break;  // GL_SHADER_TYPE (not tracked)
        default: unknown(c, "glGetShaderiv", c->r[1]);
        }
        st32(c->r[2], v); } END,
    F(glGetProgramiv) {
        std::lock_guard<std::mutex> lk(G);
        uint32_t v;
        switch (c->r[1]) {
        case 0x8B82: case 0x8B83: v = 1; break;  // GL_LINK_STATUS, GL_VALIDATE_STATUS
        case 0x8B84: v = 0; break;               // GL_INFO_LOG_LENGTH
        case 0x8B86: v = (uint32_t)uniforms_of(c->r[0]).size(); break;  // GL_ACTIVE_UNIFORMS
        case 0x8B87: {                                                   // GL_ACTIVE_UNIFORM_MAX_LENGTH
            v = 0;
            for (auto& u : uniforms_of(c->r[0])) v = std::max<uint32_t>(v, (uint32_t)u.name.size() + 4);
            break;
        }
        default: unknown(c, "glGetProgramiv", c->r[1]);
        }
        st32(c->r[2], v); } END,
    F(glGetActiveUniform) {  // (program, index, bufSize, GLsizei* length, GLint* size, GLenum* type, GLchar* name)
        std::lock_guard<std::mutex> lk(G);
        const auto& us = uniforms_of(c->r[0]);
        if (c->r[1] >= us.size()) import_fatal(c, "glGetActiveUniform: index out of range");
        const Uniform& u = us[c->r[1]];
        std::string name = u.size > 1 ? u.name + "[0]" : u.name;
        uint32_t cap = c->r[2], len = cap ? (uint32_t)std::min<size_t>(name.size(), cap - 1) : 0;
        uint32_t out_len = c->r[3], out_size = import_arg(c, 4), out_type = import_arg(c, 5), out_name = import_arg(c, 6);
        if (cap && out_name) { std::memcpy(g_guest_mem + out_name, name.data(), len); st8(out_name + len, 0); }
        if (out_len) st32(out_len, len);
        if (out_size) st32(out_size, u.size);
        if (out_type) st32(out_type, u.type); } END,
    F(glGetUniformLocation) {
        std::lock_guard<std::mutex> lk(G);
        std::string name = guest_string(c->r[1]);
        if (name.size() > 3 && name.compare(name.size() - 3, 3, "[0]") == 0) name.resize(name.size() - 3);
        const auto& us = uniforms_of(c->r[0]);
        int32_t loc = -1, base = 0;
        for (auto& u : us) {
            if (u.name == name) { loc = base; break; }
            base += (int32_t)u.size;  // array elements get consecutive locations
        }
        c->r[0] = (uint32_t)loc; } END,
    F(glUseProgram) { std::lock_guard<std::mutex> lk(G); g_program = c->r[0]; } END,
    NOP(glUniform1i), NOP(glUniform1fv), NOP(glUniform2fv), NOP(glUniform3fv), NOP(glUniform4fv),
    NOP(glUniformMatrix2fv), NOP(glUniformMatrix3fv), NOP(glUniformMatrix4fv),

    // ---- state and drawing ----
    NOP(glActiveTexture), NOP(glBlendEquationSeparate), NOP(glBlendFuncSeparate), NOP(glClearColor),
    NOP(glClearDepthf), NOP(glClearStencil), NOP(glColorMask), NOP(glCullFace), NOP(glDepthFunc),
    NOP(glDepthMask), NOP(glDisable), NOP(glEnable), NOP(glDisableVertexAttribArray),
    NOP(glEnableVertexAttribArray), NOP(glFrontFace), NOP(glScissor), NOP(glStencilMask),
    NOP(glVertexAttribPointer),
    F(glViewport) {
        std::lock_guard<std::mutex> lk(G);
        for (int i = 0; i < 4; ++i) g_viewport[i] = (int32_t)import_arg(c, i); } END,
    F(glClear) { std::lock_guard<std::mutex> lk(G); ++g_frame.clears; } END,
    F(glDrawArrays) { std::lock_guard<std::mutex> lk(G); ++g_frame.draws; } END,
    F(glDrawElements) { std::lock_guard<std::mutex> lk(G); ++g_frame.draws; } END,
};

}  // namespace



std::vector<ImportDef> gles_null_imports() { return std::vector<ImportDef>(std::begin(kGl), std::end(kGl)); }

}  // namespace guest
