// SPDX-License-Identifier: BSD-2-Clause-Patent
// Y700 Elden (21H461) CLI option parser ported from SwitchAppRegistration/uicache_options.h.
#pragma once

#include <string>
#include <vector>

struct EldenUICacheOptions {
    bool all = false;
    bool list = false;
    bool respring = false;
    bool help = false;
    std::vector<std::string> paths;
    std::vector<std::string> unregister;
    std::string error;
};

static inline EldenUICacheOptions elden_uicache_parse(int argc, const char *const *argv)
{
    EldenUICacheOptions options;
    std::vector<std::string> *paths = nullptr;
    bool needs_path = false;
    for (int index = 1; index < argc; ++index) {
        const std::string argument(argv[index]);
        if (!argument.empty() && argument.front() != '-' && paths) {
            paths->push_back(argument);
            needs_path = false;
            continue;
        }
        if (needs_path) {
            options.error = "missing application path";
            return options;
        }
        paths = nullptr;
        if (argument == "-a" || argument == "--all")
            options.all = true;
        else if (argument == "-l" || argument == "--list")
            options.list = true;
        else if (argument == "-r" || argument == "--respring")
            options.respring = true;
        else if (argument == "-f" || argument == "--force" || argument == "-v" || argument == "--verbose")
            continue;
        else if (argument == "-h" || argument == "--help")
            options.help = true;
        else if (argument == "-p" || argument == "--path" || argument == "-u" || argument == "--unregister") {
            paths = argument == "-p" || argument == "--path" ? &options.paths : &options.unregister;
            needs_path = true;
        } else {
            options.error = "unsupported argument: " + argument;
            return options;
        }
    }
    if (needs_path)
        options.error = "missing application path";
    else if (!options.all && !options.list && !options.respring && !options.help && options.paths.empty() &&
             options.unregister.empty())
        options.error = "an operation is required";
    return options;
}
