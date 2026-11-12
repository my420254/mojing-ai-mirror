// Command record seeds the contract database, sends every module's cases to a
// running HotGo and writes internal/contract/testdata/<module>.json.
//
//	record -db <dsn> -hotgo http://127.0.0.1:18000 [-module tasks]
//
// With -check it writes nothing and instead compares the answers of any
// server (e.g. the gateway) with the recording, exiting 1 on a mismatch.
//
// It also serves the stubs HotGo's config points at: the Agent (-agent addr)
// and the external content services (-upstream addr).
package main

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"log"
	"net"
	"net/http"
	"os"
	"time"

	"github.com/jackc/pgx/v5/pgxpool"

	"mojing-backend/internal/contract"
)

func main() {
	dsn := flag.String("db", os.Getenv("DATABASE_URL"), "contract database")
	hotgo := flag.String("hotgo", "http://127.0.0.1:18000", "HotGo base URL")
	agentAddr := flag.String("agent", "127.0.0.1:18003", "address for the Agent stub")
	upstreamAddr := flag.String("upstream", "127.0.0.1:18004", "address for the external services stub")
	only := flag.String("module", "", "record one module")
	out := flag.String("out", "internal/contract/testdata", "output directory")
	check := flag.Bool("check", false, "compare with the recording instead of writing it")
	flag.Parse()
	if err := run(*dsn, *hotgo, *agentAddr, *upstreamAddr, *only, *out, *check); err != nil {
		log.Fatal(err)
	}
}

func run(dsn, hotgo, agentAddr, upstreamAddr, only, out string, check bool) error {
	ctx := context.Background()
	db, err := pgxpool.New(ctx, dsn)
	if err != nil {
		return err
	}
	defer db.Close()

	ln, err := net.Listen("tcp", agentAddr)
	if err != nil {
		return fmt.Errorf("agent stub: %w", err)
	}
	stub := &http.Server{Handler: contract.AgentStub(), ReadHeaderTimeout: 5 * time.Second}
	go func() {
		if err := stub.Serve(ln); !errors.Is(err, http.ErrServerClosed) {
			log.Print(err)
		}
	}()
	defer stub.Close()
	upLn, err := net.Listen("tcp", upstreamAddr)
	if err != nil {
		return fmt.Errorf("upstream stub: %w", err)
	}
	upStub := &http.Server{Handler: contract.UpstreamStub(), ReadHeaderTimeout: 5 * time.Second}
	go func() {
		if err := upStub.Serve(upLn); !errors.Is(err, http.ErrServerClosed) {
			log.Print(err)
		}
	}()
	defer upStub.Close()

	client := &http.Client{Timeout: 30 * time.Second}
	for _, m := range contract.Modules {
		if only != "" && m.Name != only {
			continue
		}
		if err := m.Seed(ctx, db); err != nil {
			return fmt.Errorf("%s seed: %w", m.Name, err)
		}
		recs := make([]contract.Recorded, 0, len(m.Cases))
		for _, c := range m.Cases {
			status, body, err := contract.Do(ctx, client, hotgo, c)
			if err != nil {
				return fmt.Errorf("%s / %s: %w", m.Name, c.Name, err)
			}
			recs = append(recs, contract.Recorded{Case: c, Status: status, Response: body})
		}
		path := contract.File(out, m.Name)
		if check {
			if err := compare(path, recs); err != nil {
				return fmt.Errorf("%s: %w", m.Name, err)
			}
			fmt.Printf("%s: %d cases match %s\n", m.Name, len(recs), path)
			continue
		}
		if err := contract.Save(path, recs); err != nil {
			return err
		}
		fmt.Printf("%s: %d cases -> %s\n", m.Name, len(recs), path)
	}
	return nil
}

func compare(path string, got []contract.Recorded) error {
	want, err := contract.Load(path)
	if err != nil {
		return err
	}
	if len(want) != len(got) {
		return fmt.Errorf("%d cases, recording has %d", len(got), len(want))
	}
	failed := 0
	for i := range want {
		norm, err := contract.Normalize(want[i].Response)
		if err != nil {
			return err
		}
		if got[i].Status != want[i].Status || string(got[i].Response) != string(norm) {
			failed++
			fmt.Printf("MISMATCH %s\n got: %s\nwant: %s\n", want[i].Name, got[i].Response, norm)
		}
	}
	if failed > 0 {
		return fmt.Errorf("%d of %d cases differ", failed, len(want))
	}
	return nil
}
