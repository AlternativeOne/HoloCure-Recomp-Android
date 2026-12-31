    .intel_syntax noprefix
    .text
    .globl fmax_sd, fmin_sd, mul_ovf, mul32_hi
fmax_sd:            # xmm0 = maxsd(xmm0, xmm1)
    maxsd xmm0, xmm1
    ret
fmin_sd:            # xmm0 = minsd(xmm0, xmm1)
    minsd xmm0, xmm1
    ret
mul_ovf:            # rcx * rdx, or -1 on unsigned overflow (as operator new[] guards it)
    mov  rax, rcx
    mul  rdx
    mov  rcx, -1
    cmovo rax, rcx
    ret
mul32_hi:           # high half of ecx * edx
    mov  eax, ecx
    mul  edx
    mov  eax, edx
    ret
