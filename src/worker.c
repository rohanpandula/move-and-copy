// The signed helper runs only the packaged engine, in isolated CPython.
// No command-line interpreter, user site packages or current-directory imports.
#include <Python.h>
#include <CommonCrypto/CommonDigest.h>
#include <mach-o/dyld.h>
#include <libgen.h>
#include <limits.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

typedef struct {
    PyObject_HEAD
    CC_SHA256_CTX ctx;
} MCSha256Object;

static PyTypeObject MCSha256Type;

static void mc_sha256_feed(CC_SHA256_CTX *ctx, const uint8_t *data, Py_ssize_t len) {
    while (len > 0) {
        CC_LONG chunk = (len > (Py_ssize_t)UINT32_MAX) ? UINT32_MAX : (CC_LONG)len;
        CC_SHA256_Update(ctx, data, chunk);
        data += chunk;
        len -= chunk;
    }
}

static PyObject *mc_sha256_update(MCSha256Object *self, PyObject *arg) {
    Py_buffer view;
    if (PyObject_GetBuffer(arg, &view, PyBUF_SIMPLE) < 0) return NULL;
    if (view.len > 0) {
        Py_BEGIN_ALLOW_THREADS
        mc_sha256_feed(&self->ctx, (const uint8_t *)view.buf, view.len);
        Py_END_ALLOW_THREADS
    }
    PyBuffer_Release(&view);
    Py_RETURN_NONE;
}

static PyObject *mc_sha256_digest(MCSha256Object *self, PyObject *Py_UNUSED(ignored)) {
    CC_SHA256_CTX copy = self->ctx;
    unsigned char out[CC_SHA256_DIGEST_LENGTH];
    CC_SHA256_Final(out, &copy);
    return PyBytes_FromStringAndSize((const char *)out, CC_SHA256_DIGEST_LENGTH);
}

static PyObject *mc_sha256_hexdigest(MCSha256Object *self, PyObject *Py_UNUSED(ignored)) {
    static const char hex[] = "0123456789abcdef";
    CC_SHA256_CTX copy = self->ctx;
    unsigned char out[CC_SHA256_DIGEST_LENGTH];
    char buf[CC_SHA256_DIGEST_LENGTH * 2];
    CC_SHA256_Final(out, &copy);
    for (int i = 0; i < CC_SHA256_DIGEST_LENGTH; i++) {
        buf[i * 2] = hex[out[i] >> 4];
        buf[i * 2 + 1] = hex[out[i] & 0x0f];
    }
    return PyUnicode_FromStringAndSize(buf, sizeof(buf));
}

static PyMethodDef mc_sha256_methods[] = {
    {"update", (PyCFunction)mc_sha256_update, METH_O, NULL},
    {"digest", (PyCFunction)mc_sha256_digest, METH_NOARGS, NULL},
    {"hexdigest", (PyCFunction)mc_sha256_hexdigest, METH_NOARGS, NULL},
    {NULL, NULL, 0, NULL}
};

static PyTypeObject MCSha256Type = {
    PyVarObject_HEAD_INIT(NULL, 0)
    .tp_name = "_mc_sha256.SHA256",
    .tp_basicsize = sizeof(MCSha256Object),
    .tp_flags = Py_TPFLAGS_DEFAULT,
    .tp_methods = mc_sha256_methods,
};

static PyObject *mc_sha256_new(PyObject *Py_UNUSED(self), PyObject *args) {
    PyObject *initial = NULL;
    if (!PyArg_ParseTuple(args, "|O:sha256", &initial)) return NULL;
    MCSha256Object *obj = PyObject_New(MCSha256Object, &MCSha256Type);
    if (!obj) return NULL;
    CC_SHA256_Init(&obj->ctx);
    if (initial && initial != Py_None) {
        PyObject *res = mc_sha256_update(obj, initial);
        if (!res) {
            Py_DECREF(obj);
            return NULL;
        }
        Py_DECREF(res);
    }
    return (PyObject *)obj;
}

static PyMethodDef mc_module_methods[] = {
    {"sha256", mc_sha256_new, METH_VARARGS, NULL},
    {NULL, NULL, 0, NULL}
};

static struct PyModuleDef mc_sha256_module = {
    PyModuleDef_HEAD_INIT,
    "_mc_sha256",
    NULL,
    -1,
    mc_module_methods
};

static PyObject *PyInit__mc_sha256(void) {
    if (PyType_Ready(&MCSha256Type) < 0) return NULL;
    return PyModule_Create(&mc_sha256_module);
}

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

    if (PyImport_AppendInittab("_mc_sha256", PyInit__mc_sha256) < 0) return 1;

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
