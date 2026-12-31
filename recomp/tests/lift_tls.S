# TLS access exactly as MSVC emits it for an EXE (slot 0 of the TLS array).
    .intel_syntax noprefix
    .text
    .globl tls_bump
tls_bump:                         # ++(*(int*)(tls_block + 0x18)); return it
    mov  rax, qword ptr gs:[0x58]
    mov  rax, qword ptr [rax]
    mov  ecx, dword ptr [rax + 0x18]
    inc  ecx
    mov  dword ptr [rax + 0x18], ecx
    mov  eax, ecx
    ret
