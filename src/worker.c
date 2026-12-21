// The signed helper runs only the packaged engine, in isolated CPython.
// No command-line interpreter, user site packages or current-directory imports.
#include <Python.h>
#include <mach-o/dyld.h>
#include <libgen.h>
#include <limits.h>
#include <stdlib.h>
#include <string.h>

static void check(PyStatus status) {
    if (PyStatus_Exception(status)) Py_ExitStatusException(status);
}

static void add_path(PyConfig *cfg, const char *path) {
    wchar_t *decoded = Py_DecodeLocale(path, NULL);
    if (!decoded) exit(1);
    check(PyWideStringList_Append(&cfg->module_search_paths, decoded));
    PyMem_RawFree(decoded);
}

int main(int argc, char **argv) {
    char exe[PATH_MAX], resolved[PATH_MAX];
    uint32_t size = sizeof(exe);
    if (_NSGetExecutablePath(exe, &size) || !realpath(exe, resolved)) return 1;
    char *bin = dirname(resolved);
    char *libraries, *stdlib, *script;
    if (asprintf(&libraries, "%s/../Frameworks", bin) < 0 ||
        asprintf(&stdlib, "%s/../Resources/python.zip", bin) < 0 ||
        asprintf(&script, "%s/../Resources/%s.py", bin,
                 argc > 1 && !strcmp(argv[1], "catalog") ? "catalog" : "engine") < 0) return 1;

    PyConfig cfg;
    PyConfig_InitIsolatedConfig(&cfg);
    cfg.parse_argv = 0;
    cfg.site_import = 0;
    cfg.write_bytecode = 0;
    cfg.buffered_stdio = 0; // The UI must receive progress and commit requests immediately.
    cfg.module_search_paths_set = 1;
    check(PyConfig_SetBytesArgv(&cfg, argc, argv));
    check(PyConfig_SetBytesString(&cfg, &cfg.home, libraries));
    check(PyConfig_SetBytesString(&cfg, &cfg.run_filename, script));
    add_path(&cfg, stdlib);
    add_path(&cfg, libraries);
    free(libraries);
    free(stdlib);
    free(script);
    check(Py_InitializeFromConfig(&cfg));
    PyConfig_Clear(&cfg);
    return Py_RunMain();
}
