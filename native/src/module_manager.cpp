#include "webviewer/module_manager.h"

#include <arpa/inet.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <poll.h>
#include <signal.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>

#include <algorithm>
#include <cerrno>
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <thread>

namespace wv {

namespace fs = std::filesystem;

namespace {

constexpr size_t kMaxManifestBytes = 256 * 1024;
constexpr size_t kMaxHttpResponseBytes = 2 * 1024 * 1024;
constexpr int kStartupTimeoutMs = 6000;
constexpr int kTermGraceMs = 1500;

long long nowMs()
{
    using namespace std::chrono;
    return duration_cast<milliseconds>(steady_clock::now().time_since_epoch()).count();
}

std::string toLowerCopy(std::string s)
{
    for (char& c : s) {
        if (c >= 'A' && c <= 'Z') c = static_cast<char>(c - 'A' + 'a');
    }
    return s;
}

std::string trimCopy(const std::string& s)
{
    size_t b = 0, e = s.size();
    while (b < e && (s[b] == ' ' || s[b] == '\t' || s[b] == '\r' || s[b] == '\n')) ++b;
    while (e > b && (s[e - 1] == ' ' || s[e - 1] == '\t' || s[e - 1] == '\r' || s[e - 1] == '\n')) --e;
    return s.substr(b, e - b);
}

bool waitReap(pid_t pid, int timeout_ms, int& out_status)
{
    const long long deadline = nowMs() + timeout_ms;
    for (;;) {
        int status = 0;
        const pid_t r = waitpid(pid, &status, WNOHANG);
        if (r == pid) {
            out_status = status;
            return true;
        }
        if (r < 0 && errno != EINTR) return true; // ECHILD: already reaped
        if (nowMs() >= deadline) return false;
        std::this_thread::sleep_for(std::chrono::milliseconds(15));
    }
}

int decodeChunked(const std::string& in, std::string& out)
{
    size_t pos = 0;
    out.clear();
    while (pos < in.size()) {
        const size_t eol = in.find("\r\n", pos);
        if (eol == std::string::npos) return -1;
        const std::string size_str = trimCopy(in.substr(pos, eol - pos));
        char* end = nullptr;
        const unsigned long len = std::strtoul(size_str.c_str(), &end, 16);
        if (size_str.empty() || !end || *end != '\0') return -1;
        pos = eol + 2;
        if (len == 0) return 0;
        if (pos + len > in.size()) return -1;
        out.append(in, pos, len);
        pos += len;
        if (in.compare(pos, 2, "\r\n") != 0) return -1;
        pos += 2;
    }
    return -1;
}

std::vector<std::string> stringArray(const json::Value* v, size_t max_items, size_t max_len, bool* ok)
{
    std::vector<std::string> out;
    *ok = true;
    if (!v) return out;
    if (!v->isArray()) {
        *ok = false;
        return out;
    }
    for (const auto& item : v->array) {
        if (!item.isString() || item.string.empty() || item.string.size() > max_len) {
            *ok = false;
            return out;
        }
        if (out.size() >= max_items) {
            *ok = false;
            return out;
        }
        out.push_back(item.string);
    }
    return out;
}

} // namespace

bool loopbackHttpRequest(int port, const std::string& method, const std::string& target,
                         const std::vector<std::pair<std::string, std::string>>& headers,
                         const std::string& body, SimpleHttpResponse& out, std::string& err,
                         int timeout_ms)
{
    out = SimpleHttpResponse{};
    if (port <= 0 || port > 65535) {
        err = "bad_port";
        return false;
    }
    const int fd = socket(AF_INET, SOCK_STREAM, 0);
    if (fd < 0) {
        err = std::string("socket: ") + std::strerror(errno);
        return false;
    }
    timeval tv{};
    tv.tv_sec = timeout_ms / 1000;
    tv.tv_usec = (timeout_ms % 1000) * 1000;
    setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
    setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof(tv));

    sockaddr_in addr{};
    addr.sin_family = AF_INET;
    addr.sin_port = htons(static_cast<uint16_t>(port));
    addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    if (connect(fd, reinterpret_cast<sockaddr*>(&addr), sizeof(addr)) != 0) {
        err = std::string("connect: ") + std::strerror(errno);
        close(fd);
        return false;
    }

    std::string req = method + " " + target + " HTTP/1.1\r\nHost: 127.0.0.1:" + std::to_string(port) +
                      "\r\nConnection: close\r\n";
    for (const auto& h : headers) req += h.first + ": " + h.second + "\r\n";
    if (!body.empty() || method == "POST") req += "Content-Length: " + std::to_string(body.size()) + "\r\n";
    req += "\r\n";
    req += body;

    size_t sent = 0;
    while (sent < req.size()) {
        const ssize_t n = send(fd, req.data() + sent, req.size() - sent, MSG_NOSIGNAL);
        if (n <= 0) {
            if (n < 0 && errno == EINTR) continue;
            err = std::string("send: ") + std::strerror(errno);
            close(fd);
            return false;
        }
        sent += static_cast<size_t>(n);
    }

    std::string raw;
    char buf[8192];
    for (;;) {
        const ssize_t n = recv(fd, buf, sizeof(buf), 0);
        if (n > 0) {
            raw.append(buf, static_cast<size_t>(n));
            if (raw.size() > kMaxHttpResponseBytes) {
                err = "response_too_large";
                close(fd);
                return false;
            }
            continue;
        }
        if (n == 0) break;
        if (errno == EINTR) continue;
        err = std::string("recv: ") + std::strerror(errno);
        close(fd);
        return false;
    }
    close(fd);

    const size_t head_end = raw.find("\r\n\r\n");
    if (head_end == std::string::npos) {
        err = "malformed_response";
        return false;
    }
    const std::string head = raw.substr(0, head_end);
    std::string payload = raw.substr(head_end + 4);

    size_t pos = 0;
    bool first = true;
    bool chunked = false;
    while (pos <= head.size()) {
        size_t eol = head.find("\r\n", pos);
        if (eol == std::string::npos) eol = head.size();
        const std::string line = head.substr(pos, eol - pos);
        pos = eol + 2;
        if (first) {
            first = false;
            // "HTTP/1.1 200 OK"
            const size_t sp = line.find(' ');
            if (sp == std::string::npos) {
                err = "malformed_status_line";
                return false;
            }
            out.status = std::atoi(line.c_str() + sp + 1);
            if (out.status <= 0) {
                err = "malformed_status_line";
                return false;
            }
            continue;
        }
        const size_t colon = line.find(':');
        if (colon == std::string::npos) continue;
        const std::string key = toLowerCopy(trimCopy(line.substr(0, colon)));
        const std::string val = trimCopy(line.substr(colon + 1));
        out.headers[key] = val;
        if (key == "content-type") out.content_type = val;
        if (key == "transfer-encoding" && toLowerCopy(val).find("chunked") != std::string::npos) chunked = true;
    }

    if (chunked) {
        std::string decoded;
        if (decodeChunked(payload, decoded) != 0) {
            err = "malformed_chunked_body";
            return false;
        }
        out.body = std::move(decoded);
    } else if (const auto it = out.headers.find("content-length"); it != out.headers.end()) {
        try {
            const size_t want = static_cast<size_t>(std::stoull(it->second));
            if (payload.size() < want) {
                err = "truncated_body";
                return false;
            }
            if (payload.size() > want) payload.resize(want);
        } catch (...) {
            // keep whatever was received
        }
        out.body = std::move(payload);
    } else {
        out.body = std::move(payload);
    }
    return true;
}

// ---------------------------------------------------------------------------
// Core (mandatory) SL modules embedded in the host: always on, cannot be
// disabled. They mirror the P0 runtime closure from docs/sl-module-webification.md.
// ---------------------------------------------------------------------------

json::Value ModuleManager::coreModulesJson()
{
    struct Core {
        const char* id;
        const char* name;
        const char* desc;
    };
    static const Core kCore[] = {
        {"core.scene", "场景包运行时", "解析 .inrealm 场景包、高度场、可见性/脚印策略（LocalScenePack）"},
        {"core.world", "玩家世界", "行走、奔跑、跳跃、飞行、坐下/站起、碰撞（PlayerWorld 状态机）"},
        {"core.render", "渲染器", "three.js 天空、地形、水面、GLB 模型与点选（WebGL2）"},
        {"core.input", "输入与相机", "键盘/指针锁/触屏摇杆、第一人称相机"},
        {"core.net", "Host 协议", "HTTP + WebSocket webviewer-player/1，状态广播与意图校验"},
        {"core.ui", "HUD 与基础交互", "聊天、触碰、坐下、付款四大交互的界面外壳"},
        {"core.wallet", "沙盒钱包", "L$ 余额、付款上限校验与回执（本地模拟，不涉及真实支付）"},
    };
    json::Value arr = json::Value::arrayValue();
    for (const auto& c : kCore) {
        json::Value m = json::Value::objectValue();
        m["id"] = json::Value::stringValue(c.id);
        m["name"] = json::Value::stringValue(c.name);
        m["description"] = json::Value::stringValue(c.desc);
        m["locked"] = json::Value::booleanValue(true);
        m["embedded"] = json::Value::booleanValue(true);
        m["state"] = json::Value::stringValue("embedded");
        arr.push(std::move(m));
    }
    return arr;
}

bool ModuleManager::isCoreModule(const std::string& id) const
{
    const json::Value core = coreModulesJson();
    for (const auto& m : core.array) {
        if (m.find("id") && m.find("id")->text() == id) return true;
    }
    return false;
}

bool ModuleManager::isValidExtensionId(const std::string& id)
{
    if (id.size() < 2 || id.size() > 32) return false;
    if (id[0] < 'a' || id[0] > 'z') return false;
    for (char c : id) {
        const bool ok = (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == '-' || c == '_';
        if (!ok) return false;
    }
    return true;
}

ModuleManager::~ModuleManager()
{
    shutdown();
}

ExtensionStatus* ModuleManager::find(const std::string& id)
{
    const auto it = index_.find(id);
    return it == index_.end() ? nullptr : &exts_[it->second];
}

const ExtensionStatus* ModuleManager::find(const std::string& id) const
{
    const auto it = index_.find(id);
    return it == index_.end() ? nullptr : &exts_[it->second];
}

bool ModuleManager::hasExtension(const std::string& id) const
{
    return find(id) != nullptr;
}

bool ModuleManager::isRunning(const std::string& id) const
{
    const ExtensionStatus* st = find(id);
    return st && st->valid && st->state == "running" && st->pid > 0;
}

int ModuleManager::portOf(const std::string& id) const
{
    const ExtensionStatus* st = find(id);
    return st && st->state == "running" ? st->port : 0;
}

std::string ModuleManager::tokenOf(const std::string& id) const
{
    const ExtensionStatus* st = find(id);
    return st && st->state == "running" ? st->token : std::string();
}

std::string ModuleManager::stateOf(const std::string& id) const
{
    const ExtensionStatus* st = find(id);
    return st ? st->state : std::string();
}

bool ModuleManager::loadManifest(const std::string& dir, ExtensionStatus& out, std::string& err) const
{
    const fs::path mpath = fs::path(dir) / "manifest.json";
    std::error_code ec;
    if (!fs::is_regular_file(mpath, ec)) {
        err = "manifest.json missing";
        return false;
    }
    const uintmax_t sz = fs::file_size(mpath, ec);
    if (ec || sz > kMaxManifestBytes) {
        err = "manifest.json too large";
        return false;
    }
    std::ifstream in(mpath, std::ios::binary);
    if (!in) {
        err = "manifest.json unreadable";
        return false;
    }
    const std::string text((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>());
    json::Value doc;
    std::string perr;
    if (!json::parse(text, doc, perr) || !doc.isObject()) {
        err = "manifest.json is not a JSON object: " + perr;
        return false;
    }

    if (const json::Value* mv = doc.find("manifestVersion")) {
        if (!mv->isNumber() || static_cast<int>(mv->num()) != 1) {
            err = "unsupported manifestVersion (expected 1)";
            return false;
        }
    }
    if (const json::Value* req = doc.find("required")) {
        if (!req->isBool() || req->flag()) {
            err = "required must be false: mandatory modules are embedded in the host and locked on";
            return false;
        }
    }
    if (const json::Value* kind = doc.find("kind")) {
        if (!kind->isString() || kind->text() != "process") {
            err = "unsupported kind (only \"process\" extensions are supported)";
            return false;
        }
    }

    auto reqString = [&](const char* key, size_t max_len, std::string& dst) -> bool {
        const json::Value* v = doc.find(key);
        if (!v || !v->isString() || v->string.empty() || v->string.size() > max_len) {
            err = std::string("manifest field \"") + key + "\" missing or invalid";
            return false;
        }
        dst = v->string;
        return true;
    };

    ExtensionManifest m;
    m.dir = fs::weakly_canonical(fs::path(dir), ec).string();
    if (ec) {
        err = "cannot resolve extension directory";
        return false;
    }
    if (!reqString("id", 32, m.id) || !reqString("name", 64, m.name) || !reqString("version", 32, m.version) ||
        !reqString("entry", 200, m.entry)) {
        return false;
    }
    if (!isValidExtensionId(m.id)) {
        err = "invalid id (expected ^[a-z][a-z0-9_-]{1,31}$)";
        return false;
    }
    if (const json::Value* d = doc.find("description")) {
        if (!d->isString() || d->string.size() > 240) {
            err = "description must be a string (<= 240 chars)";
            return false;
        }
        m.description = d->string;
    }
    if (const json::Value* a = doc.find("autostart")) {
        if (!a->isBool()) {
            err = "autostart must be a boolean";
            return false;
        }
        m.autostart = a->flag();
    }
    bool ok = false;
    m.args = stringArray(doc.find("args"), 16, 200, &ok);
    if (!ok) {
        err = "args must be an array of short strings";
        return false;
    }
    m.permissions = stringArray(doc.find("permissions"), 16, 64, &ok);
    if (!ok) {
        err = "permissions must be an array of short strings";
        return false;
    }
    m.sl_modules = stringArray(doc.find("slModules"), 16, 64, &ok);
    if (!ok) {
        err = "slModules must be an array of short strings";
        return false;
    }

    // entry confinement: must be a relative path inside the extension dir.
    if (m.entry.find('\0') != std::string::npos || m.entry[0] == '/' || m.entry.find('\\') != std::string::npos) {
        err = "entry must be a relative path inside the extension directory";
        return false;
    }
    const fs::path entry_path = fs::weakly_canonical(fs::path(m.dir) / m.entry, ec);
    if (ec) {
        err = "entry not found: " + m.entry;
        return false;
    }
    const std::string entry_str = entry_path.string();
    if (entry_str != m.dir && entry_str.compare(0, m.dir.size() + 1, m.dir + "/") != 0) {
        err = "entry escapes the extension directory";
        return false;
    }
    if (!fs::is_regular_file(entry_path, ec)) {
        err = "entry is not a regular file: " + m.entry;
        return false;
    }
    const std::string ext = entry_path.extension().string();
    if (ext != ".py" && ext != ".sh" && access(entry_path.c_str(), X_OK) != 0) {
        err = "entry must be .py, .sh or an executable";
        return false;
    }
    out.manifest = std::move(m);
    out.valid = true;
    out.state = "stopped";
    return true;
}

bool ModuleManager::init(const std::string& extensions_dir, const std::string& log_dir_override,
                         const std::string& data_dir_override, std::string& out_error)
{
    extensions_dir_ = extensions_dir;
    exts_.clear();
    index_.clear();
    shutting_down_ = false;

    if (extensions_dir_.empty()) return true;

    std::error_code ec;
    const fs::path edir(extensions_dir_);
    if (!fs::is_directory(edir, ec)) {
        exts_.clear();
        return true; // no extensions installed
    }
    extensions_dir_ = fs::weakly_canonical(edir, ec).string();

    if (!log_dir_override.empty()) {
        log_dir_ = log_dir_override;
    } else if (const char* xdg = std::getenv("XDG_RUNTIME_DIR"); xdg && *xdg) {
        log_dir_ = std::string(xdg) + "/webviewer-ext";
    } else {
        log_dir_ = "/tmp/webviewer-ext-" + std::to_string(static_cast<long long>(getuid()));
    }
    fs::create_directories(log_dir_, ec);
    if (ec || !fs::is_directory(log_dir_)) {
        out_error = "cannot create extension log directory: " + log_dir_;
        return false;
    }

    // Persistent per-extension data root (each extension gets <data_dir>/<id>).
    if (!data_dir_override.empty()) {
        data_dir_ = data_dir_override;
    } else if (const char* xdg = std::getenv("XDG_DATA_HOME"); xdg && *xdg) {
        data_dir_ = std::string(xdg) + "/webviewer/ext-data";
    } else if (const char* home = std::getenv("HOME"); home && *home) {
        data_dir_ = std::string(home) + "/.local/share/webviewer/ext-data";
    } else {
        data_dir_ = log_dir_ + "-data";
    }
    fs::create_directories(data_dir_, ec);
    if (ec || !fs::is_directory(data_dir_)) {
        out_error = "cannot create extension data directory: " + data_dir_;
        return false;
    }

    std::vector<fs::path> dirs;
    for (const auto& de : fs::directory_iterator(extensions_dir_, ec)) {
        if (!de.is_directory(ec)) continue;
        const std::string name = de.path().filename().string();
        if (name.empty() || name[0] == '.') continue;
        if (!fs::is_regular_file(de.path() / "manifest.json", ec)) continue;
        dirs.push_back(de.path());
    }
    std::sort(dirs.begin(), dirs.end());

    for (const auto& d : dirs) {
        ExtensionStatus st;
        std::string err;
        const std::string dirname = d.filename().string();
        if (loadManifest(d.string(), st, err)) {
            if (find(st.manifest.id) != nullptr) {
                err = "duplicate extension id: " + st.manifest.id;
                st.valid = false;
            }
        }
        if (!st.valid) {
            st.state = "invalid";
            st.invalid_reason = err;
            st.last_error = err;
            st.manifest.id = dirname;
            st.manifest.name = dirname;
            st.manifest.dir = d.string();
        }
        const std::string key = st.manifest.id;
        // Invalid duplicates are kept in the list but not indexed for control.
        if (st.valid) {
            index_[key] = exts_.size();
        } else {
            st.manifest.id = key + "#invalid-" + std::to_string(exts_.size());
        }
        exts_.push_back(std::move(st));
    }
    return true;
}

void ModuleManager::autostart()
{
    for (const auto& st : exts_) {
        if (!st.valid || !st.manifest.autostart) continue;
        std::string err;
        if (!enable(st.manifest.id, err)) {
            std::fprintf(stderr, "[ext] autostart %s failed: %s (%s)\n", st.manifest.id.c_str(), err.c_str(),
                         st.last_error.c_str());
        }
    }
}

// ---------------------------------------------------------------------------
// Process lifecycle
// ---------------------------------------------------------------------------

int ModuleManager::reserveLoopbackPort()
{
    const int fd = socket(AF_INET, SOCK_STREAM, 0);
    if (fd < 0) return 0;
    int one = 1;
    setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &one, sizeof(one));
    sockaddr_in addr{};
    addr.sin_family = AF_INET;
    addr.sin_port = htons(0);
    addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    int port = 0;
    if (bind(fd, reinterpret_cast<sockaddr*>(&addr), sizeof(addr)) == 0) {
        socklen_t len = sizeof(addr);
        if (getsockname(fd, reinterpret_cast<sockaddr*>(&addr), &len) == 0) port = ntohs(addr.sin_port);
    }
    close(fd);
    return port;
}

std::string ModuleManager::randomToken()
{
    unsigned char bytes[16] = {0};
    bool got = false;
    const int fd = open("/dev/urandom", O_RDONLY | O_CLOEXEC);
    if (fd >= 0) {
        const ssize_t n = read(fd, bytes, sizeof(bytes));
        got = n == static_cast<ssize_t>(sizeof(bytes));
        close(fd);
    }
    if (!got) {
        for (size_t i = 0; i < sizeof(bytes); ++i) bytes[i] = static_cast<unsigned char>(rand() & 0xFF);
    }
    static const char* hex = "0123456789abcdef";
    std::string out;
    out.reserve(32);
    for (unsigned char b : bytes) {
        out.push_back(hex[b >> 4]);
        out.push_back(hex[b & 0xF]);
    }
    return out;
}

std::string ModuleManager::tailFile(const std::string& path, size_t max_bytes)
{
    std::ifstream in(path, std::ios::binary | std::ios::ate);
    if (!in) return std::string();
    const std::streamoff sz = in.tellg();
    if (sz <= 0) return std::string();
    const std::streamoff start = sz > static_cast<std::streamoff>(max_bytes) ? sz - static_cast<std::streamoff>(max_bytes) : 0;
    in.seekg(start);
    std::string out(static_cast<size_t>(sz - start), '\0');
    in.read(out.data(), static_cast<std::streamsize>(out.size()));
    // collapse newlines so it reads well inside JSON/log lines
    for (char& c : out) {
        if (c == '\n' || c == '\r') c = ' ';
    }
    while (!out.empty() && out.back() == ' ') out.pop_back();
    return out;
}

bool ModuleManager::healthCheck(const ExtensionStatus& st, int timeout_ms, std::string& err) const
{
    SimpleHttpResponse resp;
    const std::vector<std::pair<std::string, std::string>> headers{{"X-WV-Ext-Token", st.token},
                                                                    {"Accept", "application/json"}};
    if (!loopbackHttpRequest(st.port, "GET", "/health", headers, "", resp, err, timeout_ms)) return false;
    if (resp.status != 200) {
        err = "health status " + std::to_string(resp.status);
        return false;
    }
    json::Value doc;
    std::string perr;
    if (!json::parse(resp.body, doc, perr) || !doc.isObject()) {
        err = "health is not JSON";
        return false;
    }
    const json::Value* ok = doc.find("ok");
    const json::Value* id = doc.find("id");
    if (!ok || !ok->isBool() || !ok->flag()) {
        err = "health not ok";
        return false;
    }
    if (id && id->isString() && id->text() != st.manifest.id) {
        err = "health id mismatch";
        return false;
    }
    return true;
}

bool ModuleManager::spawnLocked(ExtensionStatus& st, std::string& out_error)
{
    const ExtensionManifest& m = st.manifest;
    const int port = reserveLoopbackPort();
    if (port <= 0) {
        out_error = "spawn_failed";
        st.last_error = "no free loopback port";
        st.state = "failed";
        return false;
    }
    st.port = port;
    st.token = randomToken();

    std::error_code ec;
    const fs::path log_path = fs::path(log_dir_) / (m.id + ".log");
    st.log_path = log_path.string();
    const int logfd = open(st.log_path.c_str(), O_CREAT | O_WRONLY | O_APPEND | O_CLOEXEC, 0600);
    if (logfd < 0) {
        out_error = "spawn_failed";
        st.last_error = std::string("cannot open log file: ") + std::strerror(errno);
        st.state = "failed";
        return false;
    }
    // A single header line per launch keeps the log readable across restarts.
    {
        const std::string banner = "\n--- [" + std::to_string(nowMs()) + "] starting extension " + m.id + " v" +
                                   m.version + " on 127.0.0.1:" + std::to_string(port) + " ---\n";
        (void)!write(logfd, banner.data(), banner.size());
    }

    // Resolve argv before fork() so the child only touches prepared buffers.
    const fs::path entry_abs = fs::path(m.dir) / m.entry;
    std::vector<std::string> argv_storage;
    if (entry_abs.extension() == ".py") {
        argv_storage.push_back("python3");
        argv_storage.push_back(entry_abs.string());
    } else if (entry_abs.extension() == ".sh") {
        argv_storage.push_back("/bin/sh");
        argv_storage.push_back(entry_abs.string());
    } else {
        argv_storage.push_back(entry_abs.string());
    }
    for (const auto& a : m.args) argv_storage.push_back(a);
    std::vector<char*> argv;
    argv.reserve(argv_storage.size() + 1);
    for (auto& s : argv_storage) argv.push_back(const_cast<char*>(s.c_str()));
    argv.push_back(nullptr);

    // Per-extension persistent data directory (0700), created on demand.
    std::error_code dec;
    const fs::path data_path = fs::path(data_dir_) / m.id;
    fs::create_directories(data_path, dec);
    fs::permissions(data_path, fs::perms::owner_all, fs::perm_options::replace, dec);

    // Shared SDK: extensions/_sdk on PYTHONPATH (if present) so every .py
    // extension can `import wv_ext`.
    std::string sdk_pythonpath;
    bool has_sdk = false;
    {
        std::error_code sec;
        const fs::path sdk_dir = fs::path(extensions_dir_) / "_sdk";
        if (!extensions_dir_.empty() && fs::is_directory(sdk_dir, sec)) {
            has_sdk = true;
            const char* cur_pp = std::getenv("PYTHONPATH");
            sdk_pythonpath = sdk_dir.string();
            if (cur_pp && *cur_pp) sdk_pythonpath += std::string(":") + cur_pp;
        }
    }

    const std::string env_id = "WV_EXT_ID=" + m.id;
    const std::string env_port = "WV_EXT_PORT=" + std::to_string(port);
    const std::string env_token = "WV_EXT_TOKEN=" + st.token;
    const std::string env_dir = "WV_EXT_DIR=" + m.dir;
    const std::string env_ver = "WV_EXT_VERSION=" + m.version;
    const std::string env_api = "WV_EXT_API=webviewer-ext/1";
    const std::string env_data = "WV_EXT_DATA_DIR=" + data_path.string();

    const pid_t pid = fork();
    if (pid < 0) {
        close(logfd);
        out_error = "spawn_failed";
        st.last_error = std::string("fork failed: ") + std::strerror(errno);
        st.state = "failed";
        return false;
    }
    if (pid == 0) {
        // Child: new session so the host can signal the whole process group.
        setsid();
        const int devnull = open("/dev/null", O_RDONLY);
        if (devnull >= 0) {
            dup2(devnull, STDIN_FILENO);
            if (devnull > STDERR_FILENO) close(devnull);
        }
        dup2(logfd, STDOUT_FILENO);
        dup2(logfd, STDERR_FILENO);
        if (logfd > STDERR_FILENO) close(logfd);
        if (chdir(m.dir.c_str()) != 0) _exit(126);
        setenv("WV_EXT_ID", env_id.c_str() + std::strlen("WV_EXT_ID="), 1);
        setenv("WV_EXT_PORT", env_port.c_str() + std::strlen("WV_EXT_PORT="), 1);
        setenv("WV_EXT_TOKEN", env_token.c_str() + std::strlen("WV_EXT_TOKEN="), 1);
        setenv("WV_EXT_DIR", env_dir.c_str() + std::strlen("WV_EXT_DIR="), 1);
        setenv("WV_EXT_VERSION", env_ver.c_str() + std::strlen("WV_EXT_VERSION="), 1);
        setenv("WV_EXT_API", env_api.c_str() + std::strlen("WV_EXT_API="), 1);
        setenv("WV_EXT_DATA_DIR", env_data.c_str() + std::strlen("WV_EXT_DATA_DIR="), 1);
        if (has_sdk) setenv("PYTHONPATH", sdk_pythonpath.c_str(), 1);
        execvp(argv[0], argv.data());
        _exit(127);
    }
    close(logfd);

    st.pid = pid;
    st.state = "starting";
    st.started_at_ms = nowMs();
    st.last_error.clear();
    st.last_signal.clear();
    st.last_exit_code = 0;
    st.has_exit_code = false;

    const long long deadline = nowMs() + kStartupTimeoutMs;
    std::string last_health_err = "not checked";
    while (nowMs() < deadline) {
        int status = 0;
        const pid_t r = waitpid(pid, &status, WNOHANG);
        if (r == pid) {
            kill(-pid, SIGKILL); // sweep any children left in the group
            st.has_exit_code = true;
            st.last_exit_code = WIFEXITED(status) ? WEXITSTATUS(status) : 128 + WTERMSIG(status);
            st.last_pid = pid;
            st.pid = 0;
            st.state = "failed";
            st.last_error = "exited during startup (code " + std::to_string(st.last_exit_code) + "): " +
                            tailFile(st.log_path, 400);
            out_error = "startup_failed";
            return false;
        }
        std::string herr;
        if (healthCheck(st, 350, herr)) {
            st.state = "running";
            st.started_at_ms = nowMs();
            st.last_error.clear();
            return true;
        }
        last_health_err = herr;
        std::this_thread::sleep_for(std::chrono::milliseconds(60));
    }

    // Timed out: kill the process group we just created.
    terminate(st, true);
    st.state = "failed";
    st.last_error = "health check timed out (" + std::to_string(kStartupTimeoutMs) + " ms, last: " + last_health_err +
                    "); process group killed: " + tailFile(st.log_path, 300);
    out_error = "health_timeout";
    return false;
}

void ModuleManager::terminate(ExtensionStatus& st, bool graceful)
{
    const pid_t pid = st.pid;
    if (pid <= 0) return;
    int status = 0;
    bool reaped = false;
    if (graceful) {
        if (kill(-pid, SIGTERM) != 0) kill(pid, SIGTERM);
        reaped = waitReap(pid, kTermGraceMs, status);
        if (reaped) st.last_signal = "SIGTERM";
    }
    if (!reaped) {
        if (kill(-pid, SIGKILL) != 0) kill(pid, SIGKILL);
        if (waitReap(pid, 1500, status)) {
            st.last_signal = "SIGKILL";
            reaped = true;
        }
    }
    // Sweep any straggler that stayed in the process group after the leader exited.
    kill(-pid, SIGKILL);
    if (reaped) {
        st.has_exit_code = true;
        st.last_exit_code = WIFEXITED(status) ? WEXITSTATUS(status)
                                              : (WIFSIGNALED(status) ? 128 + WTERMSIG(status) : 0);
    }
    st.last_pid = pid;
    st.pid = 0;
}

bool ModuleManager::enable(const std::string& id, std::string& out_error)
{
    if (isCoreModule(id)) {
        out_error = "core_module_locked";
        return false;
    }
    ExtensionStatus* st = find(id);
    if (!st) {
        out_error = "unknown_extension";
        return false;
    }
    if (!st->valid) {
        out_error = "invalid_manifest";
        return false;
    }
    if (st->state == "running" && st->pid > 0) return true;
    if (st->state == "starting") return true;
    return spawnLocked(*st, out_error);
}

bool ModuleManager::disable(const std::string& id, std::string& out_error)
{
    if (isCoreModule(id)) {
        out_error = "core_module_locked";
        return false;
    }
    ExtensionStatus* st = find(id);
    if (!st) {
        out_error = "unknown_extension";
        return false;
    }
    if (!st->valid) {
        out_error = "invalid_manifest";
        return false;
    }
    if (st->state == "running" || st->state == "starting") {
        terminate(*st, true);
    }
    st->state = "stopped";
    st->last_error.clear();
    return true;
}

bool ModuleManager::restart(const std::string& id, std::string& out_error)
{
    if (isCoreModule(id)) {
        out_error = "core_module_locked";
        return false;
    }
    ExtensionStatus* st = find(id);
    if (!st) {
        out_error = "unknown_extension";
        return false;
    }
    if (!st->valid) {
        out_error = "invalid_manifest";
        return false;
    }
    if (st->state == "running" || st->state == "starting") {
        terminate(*st, true);
    }
    st->state = "stopped";
    st->last_error.clear();
    return spawnLocked(*st, out_error);
}

void ModuleManager::poll()
{
    for (auto& st : exts_) {
        if (st.state != "running" || st.pid <= 0) continue;
        int status = 0;
        const pid_t r = waitpid(st.pid, &status, WNOHANG);
        if (r != st.pid) continue;
        // Leader exited on its own: sweep the rest of its process group.
        kill(-st.pid, SIGKILL);
        st.last_pid = st.pid;
        st.pid = 0;
        st.has_exit_code = true;
        st.last_exit_code = WIFEXITED(status) ? WEXITSTATUS(status)
                                              : (WIFSIGNALED(status) ? 128 + WTERMSIG(status) : 0);
        st.state = "crashed";
        st.last_error = "process exited unexpectedly (code " + std::to_string(st.last_exit_code) + "): " +
                        tailFile(st.log_path, 300);
    }
}

void ModuleManager::shutdown()
{
    if (shutting_down_) return;
    shutting_down_ = true;
    for (auto& st : exts_) {
        if ((st.state == "running" || st.state == "starting") && st.pid > 0) {
            terminate(st, true);
        }
        if (st.state == "running" || st.state == "starting") st.state = "stopped";
    }
}

// ---------------------------------------------------------------------------
// JSON views
// ---------------------------------------------------------------------------

json::Value ModuleManager::statusJson(const std::string& id) const
{
    const ExtensionStatus* st = find(id);
    if (!st) return json::Value::null();
    json::Value o = json::Value::objectValue();
    o["id"] = json::Value::stringValue(st->manifest.id);
    o["name"] = json::Value::stringValue(st->manifest.name);
    o["version"] = json::Value::stringValue(st->manifest.version);
    o["description"] = json::Value::stringValue(st->manifest.description);
    o["valid"] = json::Value::booleanValue(st->valid);
    o["state"] = json::Value::stringValue(st->state);
    o["enabled"] = json::Value::booleanValue(st->valid && (st->state == "running" || st->state == "starting"));
    o["pid"] = json::Value::numberValue(static_cast<double>(st->pid));
    o["port"] = json::Value::numberValue(static_cast<double>(st->state == "running" ? st->port : 0));
    o["autostart"] = json::Value::booleanValue(st->manifest.autostart);
    o["lastPid"] = json::Value::numberValue(static_cast<double>(st->last_pid));
    o["lastSignal"] = json::Value::stringValue(st->last_signal);
    if (st->has_exit_code) {
        o["lastExitCode"] = json::Value::numberValue(static_cast<double>(st->last_exit_code));
    } else {
        o["lastExitCode"] = json::Value::null();
    }
    o["lastError"] = json::Value::stringValue(st->last_error.empty() ? st->invalid_reason : st->last_error);
    o["logPath"] = json::Value::stringValue(st->log_path);
    o["uptimeMs"] = (st->state == "running" && st->started_at_ms > 0)
                        ? json::Value::numberValue(static_cast<double>(std::max(0LL, nowMs() - st->started_at_ms)))
                        : json::Value::numberValue(0);
    json::Value perms = json::Value::arrayValue();
    for (const auto& p : st->manifest.permissions) perms.push(json::Value::stringValue(p));
    o["permissions"] = std::move(perms);
    json::Value slm = json::Value::arrayValue();
    for (const auto& s : st->manifest.sl_modules) slm.push(json::Value::stringValue(s));
    o["slModules"] = std::move(slm);
    return o;
}

json::Value ModuleManager::listJson() const
{
    json::Value out = json::Value::objectValue();
    out["extensionsDir"] = json::Value::stringValue(extensions_dir_);
    out["core"] = coreModulesJson();
    json::Value arr = json::Value::arrayValue();
    int running = 0;
    for (const auto& st : exts_) {
        if (!st.valid) {
            json::Value o = json::Value::objectValue();
            o["id"] = json::Value::stringValue(st.manifest.id);
            o["name"] = json::Value::stringValue(st.manifest.name);
            o["version"] = json::Value::stringValue(st.manifest.version);
            o["description"] = json::Value::stringValue(st.manifest.description);
            o["valid"] = json::Value::booleanValue(false);
            o["state"] = json::Value::stringValue("invalid");
            o["enabled"] = json::Value::booleanValue(false);
            o["pid"] = json::Value::numberValue(0);
            o["port"] = json::Value::numberValue(0);
            o["autostart"] = json::Value::booleanValue(false);
            o["lastPid"] = json::Value::numberValue(0);
            o["lastSignal"] = json::Value::stringValue("");
            o["lastExitCode"] = json::Value::null();
            o["lastError"] = json::Value::stringValue(st.invalid_reason);
            o["logPath"] = json::Value::stringValue("");
            o["uptimeMs"] = json::Value::numberValue(0);
            o["permissions"] = json::Value::arrayValue();
            o["slModules"] = json::Value::arrayValue();
            arr.push(std::move(o));
            continue;
        }
        arr.push(statusJson(st.manifest.id));
        if (st.state == "running") ++running;
    }
    out["runningCount"] = json::Value::numberValue(running);
    out["totalCount"] = json::Value::numberValue(static_cast<double>(exts_.size()));
    out["extensions"] = std::move(arr);
    return out;
}

} // namespace wv