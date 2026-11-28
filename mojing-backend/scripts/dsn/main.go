// Command dsn prints the Postgres URL resolved from the same config the
// service uses. Local tooling only; do not log its output.
package main

import (
	"fmt"
	"os"

	"mojing-backend/internal/config"
)

func main() {
	cfg, err := config.LoadDatabase()
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
	fmt.Print(cfg.URL)
}
