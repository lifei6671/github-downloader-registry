package app

import (
	"bytes"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"

	"github.com/lifei6671/github-downloader/internal/catalog"
)

const (
	candidateDir   = "REGISTRY_COMPAT_DIR"
	candidateBase  = "catalog.json"
	previousBase   = "previous.json"
	legacyImages   = "icons.json"
	contentsPrefix = "/contents/"
	legacyParts    = "icons-*.part"
	legacyIndex    = "icons-index.json"
	checkReport    = "revision=%d packages=%d icons=%d plans=%d repository=%s asset=%d"
)

// Compiled inside each unmodified released app package, using its in-memory
// GitHub transport. Only its historical endpoints are made available.
func TestLegacyPublication(t *testing.T) {
	dir := os.Getenv(candidateDir)
	read := func(name string) []byte {
		data, err := os.ReadFile(filepath.Join(dir, name))
		mustCatalog(t, err)
		return data
	}
	ctx := t.Context()
	a, err := Open(ctx, t.TempDir(), true)
	mustCatalog(t, err)
	defer a.Close()
	r := &marketPartsReader{catalogHTTP: marketReader(t)}
	r.data = read(previousBase)
	a.catalog.reader = r
	a.GitHub.HTTP = r
	a.GitHub.Account = nil
	before, err := a.MarketView(ctx, MarketStart)
	mustCatalog(t, err)
	r.sha, r.data, r.icons = nextHashChar, read(candidateBase), read(legacyImages)
	pack, err := catalog.ReadIcons(bytes.NewReader(r.icons))
	mustCatalog(t, err)
	if pack.ID != before.Binding.UUID || pack.Snapshot != catalog.Digest(r.data) {
		t.Fatal(catalog.ErrChanged)
	}
	parts, err := filepath.Glob(filepath.Join(dir, legacyParts))
	mustCatalog(t, err)
	if len(parts) != emptyCount {
		r.files = map[string][]byte{sampleIconIndex: read(legacyIndex)}
		for _, path := range parts {
			name := filepath.Base(path)
			r.files[contentsPrefix+name] = read(name)
		}
	}
	v, err := a.MarketView(ctx, MarketRefresh)
	mustCatalog(t, err)
	if v.Binding.Commit != strings.Repeat(nextHashChar, shaLength) || v.Binding.Hash != catalog.Digest(r.data) ||
		v.Binding.Reason != emptyString || !v.Binding.Enabled || len(v.Items) == emptyCount {
		t.Fatal(v.Binding.Revision, v.Binding.Reason, len(v.Items))
	}
	var cache marketIconCache
	mustCatalog(t, a.Store.Get(ctx, marketIconCacheKey, &cache))
	if cache.Commit != v.Binding.Commit {
		t.Fatal(cache.Commit, v.Binding.Commit)
	}
	full, err := catalog.ReadIcons(bytes.NewReader(cache.Data))
	mustCatalog(t, err)
	if full.Snapshot != v.Binding.Hash || full.ID != v.Binding.UUID || len(v.Icons) != len(full.Icons) {
		t.Fatal(catalog.ErrChanged)
	}

	// Build every available snapshot plan. Exercise the full database and
	// download queue path once, without scheduling hundreds of transfers.
	expected := make(map[string][]catalog.Asset)
	for _, app := range full.Apps {
		if len(app.Assets) != emptyCount {
			expected[app.ID] = app.Assets
		}
	}
	plans := emptyCount
	var selected CatalogChoice
	for i := range v.Items {
		item := &v.Items[i]
		if assets, ok := expected[item.Package.ID]; ok {
			if item.Display.Release == nil || !slices.Equal(assets, item.MarketAssets()) {
				t.Fatal(item.Package.ID, catalog.ErrChanged)
			}
			delete(expected, item.Package.ID)
		}
		if item.Display.Release == nil || len(item.MarketAssets()) == emptyCount {
			continue
		}
		p := item.Package
		choice := CatalogChoice{SourceID: v.Binding.ID, PackageID: p.ID, Hash: p.Hash(), Snapshot: v.Binding.Hash, Commit: v.Binding.Commit}
		plan, err := marketSnapshotPlan(v.Binding, *item, choice)
		if err != nil {
			t.Fatal(p.ID, err)
		}
		if plan.RepoID != p.Repository.NumericID() || len(plan.Files) == emptyCount || plan.Tag != item.Display.Release.Tag {
			t.Fatal(p.ID, plan.Tag)
		}
		if plans == emptyCount {
			selected = choice
		}
		plans++
	}
	if plans == emptyCount || len(expected) != emptyCount {
		t.Fatal(ErrSelectAsset)
	}
	plan, err := a.PreviewMarketDownload(ctx, selected)
	mustCatalog(t, err)
	if len(plan.Files) == emptyCount {
		t.Fatal(selected.PackageID, ErrSelectAsset)
	}
	id := plan.Files[firstIndex].Asset.ID
	result, err := a.EnqueueCatalog(ctx, plan, []int64{id}, t.TempDir())
	mustCatalog(t, err)
	tasks := a.Downloads.Tasks()
	if len(result.Added) != singleItem || len(tasks) != singleItem || tasks[firstIndex].Resource.AssetID != id ||
		tasks[firstIndex].Resource.RepositoryID != plan.RepoID || tasks[firstIndex].CatalogOrigin == emptyString {
		t.Fatal(selected.PackageID, id, result)
	}
	t.Logf(checkReport, v.Binding.Revision, len(v.Items), len(v.Icons), plans, selected.PackageID, id)
}
