package app

import (
	"archive/zip"
	"context"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"testing"

	"github.com/lifei6671/github-downloader/internal/catalog"
	"github.com/lifei6671/github-downloader/internal/github"
	"github.com/lifei6671/github-downloader/internal/store"
)

const (
	signedFixtureDir = "REGISTRY_COMPAT_DIR"
	initialHead      = "catalog-head.json"
	renewedHead      = "renewal.json"
	revokedHead      = "withdrawal.json"
	revokedIndex     = "withdrawal-index.json"
	offlinePartName  = "icons-%d.part"
)

// Compiled only inside an isolated checkout of each released client. Feed
// its own strict build validator and disconnected startup the same ZIP.
func TestSignedOfflinePublication(t *testing.T) {
	dir := os.Getenv(signedFixtureDir)
	for _, name := range []string{initialHead, renewedHead, revokedHead} {
		t.Run(name, func(t *testing.T) {
			read := func(file string) []byte {
				raw, err := os.ReadFile(filepath.Join(dir, file))
				mustCatalog(t, err)
				return raw
			}
			head := read(name)
			var envelope struct{ Signed struct{ Commit string } }
			mustCatalog(t, json.Unmarshal(head, &envelope))
			binding, err := json.Marshal(github.CatalogBinding{RepoID: store.MarketRepository, OwnerID: store.MarketOwner,
				Name: github.ProjectCatalog, Commit: envelope.Signed.Commit, Representation: github.CatalogMedia, SignedHead: string(head)})
			mustCatalog(t, err)
			root := read(seedCatalogIndex)
			if name == revokedHead {
				root = read(revokedIndex)
			}
			var index struct {
				Extensions struct {
					IconsIndex      json.RawMessage `json:"icons_index"`
					Stats, Listings json.RawMessage
				}
			}
			mustCatalog(t, json.Unmarshal(root, &index))
			icons := read(seedIcons)
			if index.Extensions.IconsIndex != nil {
				icons, err = catalog.JoinIconParts(t.Context(), read(seedIconIndex), store.MarketCatalog, catalog.Digest(read(seedCatalog)), nil,
					func(_ context.Context, n int, _ string) ([]byte, error) {
						return os.ReadFile(filepath.Join(dir, fmt.Sprintf(offlinePartName, n)))
					})
				mustCatalog(t, err)
			}
			output := t.TempDir()
			path := filepath.Join(output, MarketSeedFile)
			f, err := os.Create(path)
			mustCatalog(t, err)
			z := zip.NewWriter(f)
			for _, key := range []string{seedSource, seedCatalog, seedCatalogIndex, seedStats, seedIconIndex, seedIcons, seedListings} {
				data := binding
				switch {
				case key == seedIconIndex && index.Extensions.IconsIndex == nil,
					key == seedStats && index.Extensions.Stats == nil,
					key == seedListings && index.Extensions.Listings == nil:
					continue
				case key == seedIcons:
					data = icons
				case key == seedCatalogIndex:
					data = root
				case key != seedSource:
					data = read(key)
				}
				w, err := z.Create(key)
				mustCatalog(t, err)
				_, err = w.Write(data)
				mustCatalog(t, err)
			}
			mustCatalog(t, z.Close())
			mustCatalog(t, f.Close())
			data, err := os.ReadFile(path)
			mustCatalog(t, err)
			mustCatalog(t, ValidateMarketSeed(data))
			t.Setenv(seedTestDir, output)
			TestReleaseMarketOffline(t)
		})
	}
}
