package github

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"os"
	"path/filepath"
	"testing"
	"time"

	"github.com/lifei6671/github-downloader/internal/network"
)

const (
	signedCandidateDir  = "REGISTRY_COMPAT_DIR"
	candidatePin        = "test.pub"
	candidateHead       = "catalog-head.json"
	candidateIndex      = "catalog-index.json"
	candidateList       = "catalog.json"
	candidateRenewal    = "renewal.json"
	candidateWithdrawal = "withdrawal.json"
	withdrawalIndex     = "withdrawal-index.json"
)

type registryCandidate struct {
	*signedMarketFixture
	root, list []byte
}

func (c *registryCandidate) Metadata(_ context.Context, commit string, kind network.CatalogResource, digest string) ([]byte, error) {
	sum := sha256.Sum256(c.root)
	if kind != network.CatalogRootIndex || CheckMarketArchive(string(c.data), commit, c.root) != nil || digest != hex.EncodeToString(sum[:]) {
		return nil, ErrCatalog
	}
	return c.root, nil
}

func (c *registryCandidate) Catalog(_ context.Context, commit, digest string) ([]byte, error) {
	sum := sha256.Sum256(c.list)
	if CheckMarketArchive(string(c.data), commit, c.root) != nil || digest != hex.EncodeToString(sum[:]) {
		return nil, ErrCatalog
	}
	return c.list, nil
}

func TestSignedPublication(t *testing.T) {
	read := func(name string) []byte {
		data, err := os.ReadFile(filepath.Join(os.Getenv(signedCandidateDir), name))
		if err != nil {
			t.Fatal(err)
		}
		return data
	}
	pin := marketPublicKey
	defer func() { marketPublicKey = pin }()
	marketPublicKey = string(read(candidatePin))
	head, index := read(candidateHead), read(candidateIndex)
	var envelope marketEnvelope
	if err := json.Unmarshal(head, &envelope); err != nil {
		t.Fatal(err)
	}
	if envelope.Signed.Expires <= time.Now().Unix() {
		t.Fatal(ErrMarketHead)
	}
	if err := CheckMarketArchive(string(head), envelope.Signed.Commit, index); err != nil {
		t.Fatal(err)
	}
	var root struct {
		ID       string `json:"catalog_id"`
		Snapshot string `json:"snapshot_hash"`
		Version  int
	}
	sum := sha256.Sum256(read(candidateList))
	if json.Unmarshal(index, &root) != nil || root.ID != envelope.Signed.Catalog || root.Version != marketIndexVersion || root.Snapshot != hex.EncodeToString(sum[:]) {
		t.Fatal(ErrCatalog)
	}
	// Exercise the released discovery and root decoder, including its
	// unchanged-snapshot path. No network service or public credential is used.
	source := &registryCandidate{
		signedMarketFixture: &signedMarketFixture{marketFixture: &marketFixture{t: t}, data: head},
		root:                index, list: read(candidateList),
	}
	reader := CatalogReader{Market: source, HTTP: source}
	got, err := reader.Fetch(t.Context(), ProjectCatalog, CatalogBinding{})
	if err != nil || !bytes.Equal(got.CatalogIndex, index) || !bytes.Equal(got.Data, source.list) {
		t.Fatal(ErrCatalog, err)
	}
	for _, next := range []string{candidateRenewal, candidateWithdrawal} {
		source.data = read(next)
		if next == candidateWithdrawal {
			source.root = read(withdrawalIndex)
		}
		prior := got.CatalogBinding
		prior.SnapshotHash = root.Snapshot
		got, err = reader.Fetch(t.Context(), ProjectCatalog, prior)
		if err != nil || got.SignedHead != string(source.data) || got.Data != nil ||
			next == candidateWithdrawal && !bytes.Equal(got.CatalogIndex, source.root) {
			t.Fatal(ErrMarketHead, err)
		}
	}
}
