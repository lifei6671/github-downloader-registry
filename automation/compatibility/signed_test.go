package github

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"os"
	"path/filepath"
	"testing"
	"time"
)

const (
	signedCandidateDir = "REGISTRY_COMPAT_DIR"
	candidatePin       = "test.pub"
	candidateHead      = "catalog-head.json"
	candidateIndex     = "catalog-index.json"
	candidateList      = "catalog.json"
)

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
}
