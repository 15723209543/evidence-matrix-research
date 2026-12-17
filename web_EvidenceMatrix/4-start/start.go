package main

import (
	"fmt"
	"net"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"time"
)

func main() {
	exe, err := os.Executable()
	if err != nil {
		fail(err)
		return
	}
	root := filepath.Dir(filepath.Dir(exe))
	server := filepath.Join(root, "3-back", "server.py")
	if _, err = os.Stat(server); err != nil {
		fail(err)
		return
	}
	listener, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		fail(err)
		return
	}
	port := listener.Addr().(*net.TCPAddr).Port
	listener.Close()
	var cmd *exec.Cmd
	if _, err = exec.LookPath("py"); err == nil {
		cmd = exec.Command("py", "-3", server)
	} else if _, err = exec.LookPath("python"); err == nil {
		cmd = exec.Command("python", server)
	} else {
		fail(fmt.Errorf("Python 3.10+ is required. Install Python from python.org and enable Add Python to PATH."))
		return
	}
	cmd.Dir = root
	cmd.Env = append(os.Environ(), fmt.Sprintf("EM_PORT=%d", port), "PYTHONUTF8=1")
	cmd.Stdout = os.Stdout
	cmd.Stderr = os.Stderr
	if err = cmd.Start(); err != nil {
		fail(err)
		return
	}
	address := fmt.Sprintf("http://127.0.0.1:%d", port)
	client := &http.Client{Timeout: time.Second}
	for i := 0; i < 100; i++ {
		response, e := client.Get(address + "/api/health")
		if e == nil {
			response.Body.Close()
			if response.StatusCode == 200 {
				fmt.Println("EvidenceMatrix is running at " + address)
				fmt.Println("Keep this window open. Close it to stop the server.")
				exec.Command("rundll32.exe", "url.dll,FileProtocolHandler", address).Start()
				if err = cmd.Wait(); err != nil {
					fail(err)
				}
				return
			}
		}
		time.Sleep(150 * time.Millisecond)
	}
	cmd.Process.Kill()
	fail(fmt.Errorf("Server failed to start. Check the messages above."))
}
func fail(err error) {
	fmt.Println("EvidenceMatrix: ", err)
	fmt.Println("Press Enter to close.")
	fmt.Scanln()
}
