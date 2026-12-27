#include "webviewer/host.h"

#include <csignal>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <string>
#include <arpa/inet.h>
#include <ifaddrs.h>
#include <netinet/in.h>
#include <sys/stat.h>

namespace {

wv::Host* g_host = nullptr;

extern "C" void handleSignal(int)
{
    if (g_host) g_host->requestStop();
}

void printUsage(const char* argv0)
{
    std::printf(
        "webviewer-host - InRealm Player Mode hybrid host (C++ world authority + three.js view)\n"
        "\n"
        "Usage:\n"
        "  %s --pack <scene.inrealm> [options]\n"
        "\n"
        "Options:\n"
        "  --pack <file>       .inrealm scene pack to install and play (required)\n"
        "  --library <dir>     local scene library directory\n"
        "                      (default: $XDG_DATA_HOME/webviewer/library or ~/.local/share/webviewer/library)\n"
        "  --web-root <dir>    directory containing the three.js front-end (default: ./web next to repo)\n"
        "  --bind <addr>       address to bind (default: 127.0.0.1; 0.0.0.0 = LAN / phone streaming)\n"
        "  --port <n>          TCP port, 0 = ephemeral (default: 8040)\n"
        "  --spawn <x,y[,yaw]> explicit spawn point in region-local meters (default: auto, scene centre)\n"
        "  --interactions <f>  interaction sidecar JSON (touch/seat/pay); default: <pack>.interactions.json if present\n"
        "  --token <t>         require a shared token on /api, /assets, /ext, /sl-api and /ws (auto-generated for non-loopback --bind)\n"
        "  --extensions <dir>  Edge-extension-style optional SL modules directory\n"
        "                      (default: $WEBVIEWER_EXTENSIONS or <web-root>/../extensions if present; empty = none)\n"
        "  --no-extensions     disable the extension runtime entirely (core modules only)\n"
        "  --ext-log-dir <d>   where extension process logs go (default: $XDG_RUNTIME_DIR/webviewer-ext or /tmp)\n"
        "  --ext-data-dir <d>  persistent extension data root, one subdir per extension id\n"
        "                      (default: $XDG_DATA_HOME/webviewer/ext-data or ~/.local/share/webviewer/ext-data)\n"
        "  --sl-gateway-port <n>  loopback port of the Python Second Life gateway (default: 8789, 0 = off)\n"
        "  --verbose           log connection events to stderr\n"
        "  --help              show this help\n",
        argv0);
}

bool dirExists(const std::string& p)
{
    struct stat st{};
    return stat(p.c_str(), &st) == 0 && S_ISDIR(st.st_mode);
}

std::string defaultLibraryRoot()
{
    if (const char* xdg = std::getenv("XDG_DATA_HOME"); xdg && *xdg) {
        return std::string(xdg) + "/webviewer/library";
    }
    if (const char* home = std::getenv("HOME"); home && *home) {
        return std::string(home) + "/.local/share/webviewer/library";
    }
    return "./webviewer-library";
}

std::string defaultWebRoot(const char* argv0)
{
    if (const char* env = std::getenv("WEBVIEWER_WEB_ROOT"); env && *env && dirExists(env)) return env;
    namespace fs = std::filesystem;
    std::error_code ec;
    const fs::path exe = fs::weakly_canonical(fs::path("/proc/self/exe"), ec);
    if (!ec) {
        const fs::path candidates[] = {exe.parent_path().parent_path() / "web", exe.parent_path() / "web"};
        for (const auto& c : candidates) {
            if (dirExists(c.string())) return c.string();
        }
    }
    (void)argv0;
    if (dirExists("web")) return "web";
    return std::string();
}

std::string defaultExtensionsDir(const std::string& web_root)
{
    if (const char* env = std::getenv("WEBVIEWER_EXTENSIONS"); env && *env) return env;
    if (!web_root.empty()) {
        namespace fs = std::filesystem;
        const fs::path cand = fs::path(web_root).parent_path() / "extensions";
        std::error_code ec;
        if (fs::is_directory(cand, ec)) return cand.string();
    }
    if (dirExists("extensions")) return "extensions";
    return std::string();
}

bool parseSpawn(const std::string& spec, wv::HostOptions& opts, std::string& err)
{
    float vals[3] = {0.0f, 0.0f, 0.0f};
    int count = 0;
    size_t pos = 0;
    while (pos <= spec.size() && count < 3) {
        const size_t comma = spec.find(',', pos);
        const std::string part = spec.substr(pos, comma == std::string::npos ? std::string::npos : comma - pos);
        char* end = nullptr;
        vals[count] = std::strtof(part.c_str(), &end);
        if (part.empty() || !end || *end != '\0') {
            err = "--spawn expects x,y[,yaw]";
            return false;
        }
        ++count;
        if (comma == std::string::npos) break;
        pos = comma + 1;
    }
    if (count < 2) {
        err = "--spawn expects x,y[,yaw]";
        return false;
    }
    opts.has_spawn = true;
    opts.spawn_x = vals[0];
    opts.spawn_y = vals[1];
    opts.spawn_yaw = count >= 3 ? vals[2] * 3.14159265358979f / 180.0f : 0.0f;
    return true;
}

} // namespace

int main(int argc, char** argv)
{
    wv::HostOptions opts;
    opts.library_root = defaultLibraryRoot();
    opts.web_root = defaultWebRoot(argv[0]);
    bool extensions_dir_explicit = false;

    for (int i = 1; i < argc; ++i) {
        const std::string arg = argv[i];
        auto needValue = [&](const char* name) -> const char* {
            if (i + 1 >= argc) {
                std::fprintf(stderr, "error: %s requires a value\n", name);
                std::exit(2);
            }
            return argv[++i];
        };
        if (arg == "--help" || arg == "-h") {
            printUsage(argv[0]);
            return 0;
        } else if (arg == "--pack") {
            opts.pack_path = needValue("--pack");
        } else if (arg == "--library") {
            opts.library_root = needValue("--library");
        } else if (arg == "--web-root") {
            opts.web_root = needValue("--web-root");
        } else if (arg == "--bind") {
            opts.bind_address = needValue("--bind");
        } else if (arg == "--port") {
            opts.port = std::atoi(needValue("--port"));
            if (opts.port < 0 || opts.port > 65535) {
                std::fprintf(stderr, "error: --port out of range\n");
                return 2;
            }
        } else if (arg == "--spawn") {
            std::string err;
            if (!parseSpawn(needValue("--spawn"), opts, err)) {
                std::fprintf(stderr, "error: %s\n", err.c_str());
                return 2;
            }
        } else if (arg == "--interactions") {
            opts.interactions_path = needValue("--interactions");
        } else if (arg == "--token") {
            opts.auth_token = needValue("--token");
            if (opts.auth_token.empty()) {
                std::fprintf(stderr, "error: --token must not be empty\n");
                return 2;
            }
        } else if (arg == "--extensions") {
            opts.extensions_dir = needValue("--extensions");
            extensions_dir_explicit = true;
        } else if (arg == "--no-extensions") {
            opts.extensions_dir.clear();
            extensions_dir_explicit = true;
        } else if (arg == "--ext-log-dir") {
            opts.ext_log_dir = needValue("--ext-log-dir");
        } else if (arg == "--ext-data-dir") {
            opts.ext_data_dir = needValue("--ext-data-dir");
        } else if (arg == "--sl-gateway-port") {
            opts.sl_gateway_port = std::atoi(needValue("--sl-gateway-port"));
            if (opts.sl_gateway_port < 0 || opts.sl_gateway_port > 65535) {
                std::fprintf(stderr, "error: --sl-gateway-port out of range\n");
                return 2;
            }
        } else if (arg == "--verbose") {
            opts.verbose = true;
        } else {
            std::fprintf(stderr, "error: unknown argument %s\n", arg.c_str());
            printUsage(argv[0]);
            return 2;
        }
    }
    if (opts.pack_path.empty()) {
        std::fprintf(stderr, "error: --pack <file.inrealm> is required\n");
        printUsage(argv[0]);
        return 2;
    }
    if (opts.web_root.empty() || !dirExists(opts.web_root)) {
        std::fprintf(stderr, "error: web root not found (use --web-root <dir>)\n");
        return 1;
    }

    if (!extensions_dir_explicit) opts.extensions_dir = defaultExtensionsDir(opts.web_root);

    std::signal(SIGINT, handleSignal);
    std::signal(SIGTERM, handleSignal);
    std::signal(SIGPIPE, SIG_IGN);

    wv::Host host;
    std::string err;
    if (!host.start(opts, err)) {
        std::fprintf(stderr, "webviewer-host: %s\n", err.c_str());
        return 1;
    }
    g_host = &host;
    const std::string display_host = opts.bind_address == "0.0.0.0" ? "127.0.0.1" : opts.bind_address;
    std::printf("webviewer-host listening on http://%s:%d (scene=%s, title=\"%s\", player-mode=read-only)\n",
                display_host.c_str(), host.port(), host.scene().sceneId().c_str(), host.scene().title().c_str());
    if (host.modules().size() > 0) {
        const wv::json::Value extList = host.modules().listJson();
        const wv::json::Value* running = extList.find("runningCount");
        std::printf("extensions: %zu installed from %s (running: %d)\n", host.modules().size(),
                    host.modules().extensionsDir().c_str(), running ? static_cast<int>(running->num()) : 0);
    }
    if (!host.authToken().empty()) {
        std::printf("auth token required for API/assets/ws: http://%s:%d/?token=%s\n", display_host.c_str(), host.port(),
                    host.authToken().c_str());
        if (opts.generated_token) std::fprintf(stderr, "[host] generated session token for non-loopback bind (%s)\n", opts.bind_address.c_str());
    }
    if (opts.bind_address == "0.0.0.0" || opts.bind_address == "::") {
        // Enumerate LAN IPv4 addresses so a phone on the same Wi-Fi can open the URL directly.
        ifaddrs* ifs = nullptr;
        if (getifaddrs(&ifs) == 0) {
            for (ifaddrs* it = ifs; it; it = it->ifa_next) {
                if (!it->ifa_addr || it->ifa_addr->sa_family != AF_INET) continue;
                const auto* sin = reinterpret_cast<const sockaddr_in*>(it->ifa_addr);
                char ip[INET_ADDRSTRLEN] = {0};
                if (!inet_ntop(AF_INET, &sin->sin_addr, ip, sizeof(ip))) continue;
                if (std::strncmp(ip, "127.", 4) == 0) continue;
                if (!host.authToken().empty())
                    std::printf("LAN (phone / same Wi-Fi): http://%s:%d/?token=%s\n", ip, host.port(), host.authToken().c_str());
                else
                    std::printf("LAN (phone / same Wi-Fi): http://%s:%d/\n", ip, host.port());
            }
            freeifaddrs(ifs);
        }
    }
    std::fflush(stdout);

    const int rc = host.run();
    g_host = nullptr;
    std::printf("webviewer-host stopped\n");
    return rc;
}