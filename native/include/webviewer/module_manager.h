#pragma once

// Edge-extension-style optional SL module runtime for webviewer-host.
//
// Mandatory ("core") modules are compiled into the host and locked on. Every
// other SL module is shipped as an extension directory containing manifest.json
// and is executed as its own supervised OS process group:
//   * enable  -> fork/exec in a new session, wait for loopback GET /health
//   * disable -> SIGTERM the whole process group, escalate to SIGKILL, reap
//   * crash   -> detected by poll(), group swept, surfaced as "crashed"
// Extension HTTP endpoints are never exposed directly: the host reverse-proxies
// /ext/<id>/... to 127.0.0.1:<port> and injects a per-extension secret token.

#include "json.h"

#include <sys/types.h>

#include <map>
#include <string>
#include <utility>
#include <vector>

namespace wv {

struct ExtensionManifest {
    std::string id;
    std::string name;
    std::string version;
    std::string description;
    std::string entry; // relative to the extension directory
    std::string dir;   // absolute extension directory
    std::vector<std::string> args;
    std::vector<std::string> permissions;
    std::vector<std::string> sl_modules;
    bool autostart{false};
};

struct ExtensionStatus {
    ExtensionManifest manifest;
    bool valid{false};
    std::string invalid_reason;
    // stopped | starting | running | crashed | failed | invalid
    std::string state{"stopped"};
    pid_t pid{0};
    int port{0};
    std::string token; // per-extension proxy secret, never sent to the browser
    long long started_at_ms{0};
    pid_t last_pid{0};
    int last_exit_code{0};
    bool has_exit_code{false};
    std::string last_signal; // "SIGTERM" | "SIGKILL" applied by disable()
    std::string last_error;
    std::string log_path;
};

struct SimpleHttpResponse {
    int status{0};
    std::string content_type;
    std::map<std::string, std::string> headers;
    std::string body;
};

// Minimal blocking HTTP/1.1 client for loopback sidecar traffic (extensions).
bool loopbackHttpRequest(int port, const std::string& method, const std::string& target,
                         const std::vector<std::pair<std::string, std::string>>& headers,
                         const std::string& body, SimpleHttpResponse& out, std::string& err,
                         int timeout_ms = 2000);

class ModuleManager {
public:
    ModuleManager() = default;
    ~ModuleManager();

    // Scan extensions_dir for extension directories. A missing directory is not
    // an error (zero extensions). Malformed manifests stay in the inventory as
    // state "invalid" so they show up in the manager UI.
    bool init(const std::string& extensions_dir, const std::string& log_dir_override,
              const std::string& data_dir_override, std::string& out_error);
    void shutdown();
    void autostart();
    void poll();

    // State transitions. On failure out_error carries the machine-readable code
    // (unknown_extension | core_module_locked | invalid_manifest | spawn_failed |
    // startup_failed | health_timeout) and the status keeps the detail.
    bool enable(const std::string& id, std::string& out_error);
    bool disable(const std::string& id, std::string& out_error);
    bool restart(const std::string& id, std::string& out_error);

    bool isCoreModule(const std::string& id) const;
    bool hasExtension(const std::string& id) const;
    bool isRunning(const std::string& id) const;
    int portOf(const std::string& id) const;          // 0 unless running
    std::string tokenOf(const std::string& id) const; // empty unless running
    std::string stateOf(const std::string& id) const; // empty when unknown

    json::Value listJson() const;
    json::Value statusJson(const std::string& id) const;
    const std::string& extensionsDir() const { return extensions_dir_; }
    const std::string& logDir() const { return log_dir_; }
    const std::string& dataDir() const { return data_dir_; }
    size_t size() const { return exts_.size(); }

    static json::Value coreModulesJson();
    static bool isValidExtensionId(const std::string& id);

private:
    bool loadManifest(const std::string& dir, ExtensionStatus& out, std::string& err) const;
    bool spawnLocked(ExtensionStatus& st, std::string& out_error);
    void terminate(ExtensionStatus& st, bool graceful);
    bool healthCheck(const ExtensionStatus& st, int timeout_ms, std::string& err) const;
    static int reserveLoopbackPort();
    static std::string randomToken();
    static std::string tailFile(const std::string& path, size_t max_bytes);

    ExtensionStatus* find(const std::string& id);
    const ExtensionStatus* find(const std::string& id) const;

    std::string extensions_dir_;
    std::string log_dir_;
    std::string data_dir_;
    std::vector<ExtensionStatus> exts_;
    std::map<std::string, size_t> index_;
    bool shutting_down_{false};
};

} // namespace wv