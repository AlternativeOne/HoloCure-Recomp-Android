# Windows-x64-style functions exercising lifted->lifted calls. Each is lifted
# by tools/lift.py and run on the host; see tests/test_lift_calls.py.
    .intel_syntax noprefix
    .text
    .globl caller
caller:                         # returns 0x3333 if its frame survives the call
    push rbx
    push r14
    sub  rsp, 0x28
    mov  rbx, 0x1111
    mov  r14, 0x7777
    mov  qword ptr [rsp + 0x20], 0x2222
    call callee
    mov  rax, qword ptr [rsp + 0x20]
    add  rax, rbx
    add  rsp, 0x28
    pop  r14
    pop  rbx
    ret
callee:                         # clobbers callee-saved regs, restores them
    push rbx
    push r14
    sub  rsp, 0x18
    mov  rbx, 0x9999
    mov  r14, 0
    mov  qword ptr [rsp + 8], 0
    call leaf
    add  rsp, 0x18
    pop  r14
    pop  rbx
    ret
leaf:
    mov  rax, 0
    ret
