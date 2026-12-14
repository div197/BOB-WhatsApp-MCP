//go:build windows

package main

import (
	"os"
	"syscall"
	"unsafe"
)

func enableUTF8VirtualConsole() {
	kernel32 := syscall.NewLazyDLL("kernel32.dll")
	_, _, _ = kernel32.NewProc("SetConsoleOutputCP").Call(65001)
	_, _, _ = kernel32.NewProc("SetConsoleCP").Call(65001)
	stdoutHandle := uintptr(os.Stdout.Fd())
	var mode uint32
	r1, _, _ := kernel32.NewProc("GetConsoleMode").Call(stdoutHandle, uintptr(unsafe.Pointer(&mode)))
	if r1 != 0 {
		const enableVirtualTerminalProcessing = 0x0004
		_, _, _ = kernel32.NewProc("SetConsoleMode").Call(stdoutHandle, uintptr(mode|enableVirtualTerminalProcessing))
	}
}
