"""受限子进程。加载隔离规则之后才从标准输入读取去敏的 UTF-8 文本。"""

import ctypes
import os
import resource


def restrict() -> None:
    """安装硬资源上限与 seccomp 系统调用白名单。无参数或返回，环境不支持时抛 OSError。"""
    lib = ctypes.CDLL("libseccomp.so.2")
    lib.seccomp_init.argtypes = [ctypes.c_uint32]
    lib.seccomp_init.restype = ctypes.c_void_p
    lib.seccomp_syscall_resolve_name.argtypes = [ctypes.c_char_p]
    lib.seccomp_rule_add.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int, ctypes.c_uint]
    lib.seccomp_load.argtypes = [ctypes.c_void_p]
    for name, limit in (
        (resource.RLIMIT_CPU, 1), (resource.RLIMIT_AS, 96 * 1024 * 1024),
        (resource.RLIMIT_FSIZE, 0), (resource.RLIMIT_CORE, 0), (resource.RLIMIT_NOFILE, 3),
    ):
        resource.setrlimit(name, (limit, limit))
    # 默认终止进程，不开放文件、网络、执行、派生或进程间通信接口。仅可读写继承的管道。
    context = lib.seccomp_init(0x80000000)
    if not context:
        raise OSError("无法创建过滤器")
    for name in (b"read", b"write", b"exit_group", b"exit", b"brk", b"mmap", b"munmap",
                 b"mremap", b"futex", b"rt_sigreturn"):
        number = lib.seccomp_syscall_resolve_name(name)
        if number < 0 or lib.seccomp_rule_add(context, 0x7FFF0000, number, 0):
            raise OSError("无法配置隔离规则")
    if lib.seccomp_load(context):
        raise OSError("无法启用隔离")


def count() -> None:
    """从标准输入读取有界文本并输出字符和行数。无参数或返回，输入非法或隔离失败时进程非零退出。"""
    restrict()
    data = bytearray()
    while part := os.read(0, 8192):
        data.extend(part)
        if len(data) > 64000:
            os._exit(2)
    text = data.decode("utf-8")
    os.write(1, f"{len(text)} {len(text.splitlines())}".encode("ascii"))
    os._exit(0)


if __name__ == "__main__":
    count()
