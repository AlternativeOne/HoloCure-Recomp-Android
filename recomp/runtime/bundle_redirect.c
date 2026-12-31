// Serve bundle files (game.droid, audiogroups, ...) from rt_game_dir() instead of
// the APK's assets/: link-time wraps of LoadSave, falling back to the APK.
#include <android/log.h>
#include <ctype.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#define LOGI(...) __android_log_print(ANDROID_LOG_INFO,  "yycrecomp", __VA_ARGS__)
#define LOGE(...) __android_log_print(ANDROID_LOG_ERROR, "yycrecomp", __VA_ARGS__)

const char *rt_game_dir(void);   // runtime/android_boot.c

// libyoyo
void *_ZN13MemoryManager5AllocEmPKcib(unsigned long size, const char *file,
                                      int line, _Bool clear);
void *__real__ZN8LoadSave14ReadBundleFileEPKcPj(const char *name, unsigned *size);
int   __real__ZN8LoadSave16BundleFileExistsEPKc(const char *name);
int   __real__ZN8LoadSave17GetBundleFileSizeEPKc(const char *name);

// Bundle name -> game folder path, normalised like _GetBundleFileName
// (lowercase, '\' -> '/', ' ' -> '_'). 0 if the file is not there.
static int local_path(const char *name, char *out, size_t cap, struct stat *st)
{
    const char *dir = rt_game_dir();
    if (!dir || !name || !*name) return 0;
    if (strncmp(name, "assets/", 7) == 0 || strncmp(name, "assets\\", 7) == 0)
        name += 7;
    while (*name == '/' || *name == '\\') name++;

    int n = snprintf(out, cap, "%s/", dir);
    if (n < 0 || (size_t)n >= cap) return 0;
    for (const char *p = name; *p; p++) {
        if ((size_t)n + 1 >= cap) return 0;
        char ch = *p;
        if (ch == '\\') ch = '/';
        else if (ch == ' ') ch = '_';
        else ch = (char)tolower((unsigned char)ch);
        out[n++] = ch;
    }
    out[n] = 0;
    if (strstr(out + strlen(dir), "..")) return 0;   // stay inside the folder
    return stat(out, st) == 0 && S_ISREG(st->st_mode);
}

void *__wrap__ZN8LoadSave14ReadBundleFileEPKcPj(const char *name, unsigned *size)
{
    char path[1024];
    struct stat st;
    if (!local_path(name, path, sizeof path, &st))
        return __real__ZN8LoadSave14ReadBundleFileEPKcPj(name, size);

    int fd = open(path, O_RDONLY | O_CLOEXEC);
    if (fd < 0) {
        LOGE("[bundle] open %s failed", path);
        return __real__ZN8LoadSave14ReadBundleFileEPKcPj(name, size);
    }
    size_t len = (size_t)st.st_size;
    // same shape as LoadSave::_ReadFile: one spare byte, NUL-terminated
    unsigned char *buf = _ZN13MemoryManager5AllocEmPKcib(len + 1, __FILE__, __LINE__, 0);
    size_t got = 0;
    while (buf && got < len) {
        ssize_t r = read(fd, buf + got, len - got);
        if (r <= 0) break;
        got += (size_t)r;
    }
    close(fd);
    if (!buf) { LOGE("[bundle] out of memory for %s (%zu bytes)", path, len); return 0; }
    if (got != len) LOGE("[bundle] short read on %s: %zu of %zu", path, got, len);
    buf[got] = 0;
    if (size) *size = (unsigned)got;
    LOGI("[bundle] %s <- %s (%zu bytes)", name, path, got);
    return buf;
}

int __wrap__ZN8LoadSave16BundleFileExistsEPKc(const char *name)
{
    char path[1024];
    struct stat st;
    if (local_path(name, path, sizeof path, &st)) return 1;
    return __real__ZN8LoadSave16BundleFileExistsEPKc(name);
}

// The runner's own version returns _FileExists() & 1, not a size; mirror it.
int __wrap__ZN8LoadSave17GetBundleFileSizeEPKc(const char *name)
{
    char path[1024];
    struct stat st;
    if (local_path(name, path, sizeof path, &st)) return 1;
    return __real__ZN8LoadSave17GetBundleFileSizeEPKc(name);
}
