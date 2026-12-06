// InstanceCreateForm の単体テスト
// 対応要件: OPB-REQ-F0013, F0702, F0703
//
// InstanceCreateForm.svelte（20-DESIGN-INTERNAL.md「内部設計（追加6）」
// #### lib/components/InstanceCreateForm.svelte」・17-DESIGN-version-selection-filter.md
// 参照）の想定する仕様（2026-09-03改訂、[OPB-REQ-F0013]全面改訂に伴う変更）:
//   - マウント時、`GET /api/provisioning/hosts`と`GET /api/provisioning/catalog?
//     product=redmine`（既定: 製品=Redmine。`all`パラメータは廃止、常にlist-all.json相当）
//     を呼ぶ
//   - 製品種別（Redmine/RedMica）はラジオボタンで表示し、初期表示でRedmineが選択された
//     状態とする
//   - 製品種別をRedMicaに切り替えると、`product=redmica`で`GET /api/provisioning/catalog`が
//     再取得され、選択済みのbase_imageは解除される
//   - バージョンタグの絞り込み（3段階コントロール・検索）はVersionTagPicker.svelte自身の
//     責務のため、本コンポーネント側のトグルUI・フィルタロジックは持たない
//   - `VersionTagPicker`（実物、モックしない）へ取得したgroupsをそのまま渡し、
//     `onSelect(repo, tag)`を受けてフォームの`base_image`へ`${repo}:${tag}`を設定する

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/svelte";

vi.mock("../../stores/session", () => ({
  basePath: () => "/opbase",
}));

import InstanceCreateForm from "./InstanceCreateForm.svelte";

const hostsResponse = [{ host_id: "host-a" }, { host_id: "host-b" }];

const redmineCatalog = {
  groups: [
    {
      repo: "library/redmine",
      has_latest: true,
      semver_tags: ["6.1.4", "6.1.3", "5.1.2"],
      nonsemver_tags: ["6.1.4-bookworm"],
    },
  ],
};

const redmicaCatalog = {
  groups: [
    {
      repo: "redmica/redmica",
      has_latest: false,
      semver_tags: ["3.1.7", "2.4.2"],
      nonsemver_tags: [],
    },
  ],
};

const catalogByProduct: Record<string, unknown> = {
  redmine: redmineCatalog,
  redmica: redmicaCatalog,
};

function stubFetch() {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      const parsed = new URL(url, "http://localhost");
      if (parsed.pathname.endsWith("/api/provisioning/hosts")) {
        return { ok: true, json: async () => hostsResponse };
      }
      if (parsed.pathname.endsWith("/api/provisioning/catalog")) {
        const product = parsed.searchParams.get("product") ?? "redmine";
        const body = catalogByProduct[product] ?? { groups: [] };
        return { ok: true, json: async () => body };
      }
      if (parsed.pathname.endsWith("/api/provisioning/start")) {
        return { ok: true, json: async () => ({ status: "running", job_id: "job-1" }) };
      }
      if (parsed.pathname.endsWith("/api/operations/status")) {
        return { ok: true, json: async () => ({ provisioning: { status: "running" } }) };
      }
      return { ok: true, json: async () => ({ groups: [] }) };
    }),
  );
}

/** fetchの呼び出し履歴の中に、指定したproductでカタログを取得した呼び出しが存在するかを、
 * クエリパラメータの順序に依存せず判定する。`all`パラメータが付いていないことも確認する
 * （2026-09-03改訂で廃止されたため）。 */
function calledCatalogWith(product: string): boolean {
  return vi.mocked(fetch).mock.calls.some(([url]) => {
    const parsed = new URL(String(url), "http://localhost");
    return (
      parsed.pathname.endsWith("/api/provisioning/catalog") &&
      parsed.searchParams.get("product") === product &&
      parsed.searchParams.get("all") === null
    );
  });
}

describe("InstanceCreateForm", () => {
  beforeEach(() => {
    stubFetch();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("OPB-REQ-F0702: 製品種別はラジオボタンで表示され、初期表示でRedmineが選択されている", async () => {
    render(InstanceCreateForm);

    await waitFor(() => expect(fetch).toHaveBeenCalled());

    const redmineRadio = screen.getByRole("radio", { name: "Redmine" });
    const redmicaRadio = screen.getByRole("radio", { name: "RedMica" });
    expect(redmineRadio).toBeChecked();
    expect(redmicaRadio).not.toBeChecked();
  });

  it("OPB-REQ-F0013: マウント時にproduct=redmineでカタログを取得する" +
    "（allパラメータは付与しない、2026-09-03改訂）", async () => {
    render(InstanceCreateForm);

    await waitFor(() => expect(calledCatalogWith("redmine")).toBe(true));
  });

  it("OPB-REQ-F0702: 製品種別をRedMicaに切り替えるとカタログが再取得される", async () => {
    render(InstanceCreateForm);
    await waitFor(() => expect(fetch).toHaveBeenCalled());

    await fireEvent.click(screen.getByRole("radio", { name: "RedMica" }));

    await waitFor(() => expect(calledCatalogWith("redmica")).toBe(true));
  });

  it("OPB-REQ-F0013: 使用するイメージを選択のセクションが表示され、" +
    "VersionTagPickerへ取得したgroupsが渡される（library/redmineが選択候補として" +
    "表示される）", async () => {
    render(InstanceCreateForm);

    await waitFor(() => expect(screen.getByRole("group", { name: "library/redmine" })).toBeInTheDocument());
  });

  it("OPB-REQ-F0703: VersionTagPickerで候補を選択すると、base_imageにrepo:tagが" +
    "設定される", async () => {
    render(InstanceCreateForm);
    await waitFor(() => expect(screen.getByRole("group", { name: "library/redmine" })).toBeInTheDocument());

    await fireEvent.click(screen.getByRole("button", { name: "6.1.4" }));

    const readout = screen.getByTestId("selected-base-image");
    expect(readout).toHaveTextContent("library/redmine:6.1.4");
  });

  it("OPB-REQ-F0702: 製品種別を切り替えると選択済みのbase_imageが解除される", async () => {
    render(InstanceCreateForm);
    await waitFor(() => expect(screen.getByRole("group", { name: "library/redmine" })).toBeInTheDocument());
    await fireEvent.click(screen.getByRole("button", { name: "6.1.4" }));
    expect(screen.getByTestId("selected-base-image")).toHaveTextContent("library/redmine:6.1.4");

    await fireEvent.click(screen.getByRole("radio", { name: "RedMica" }));
    await waitFor(() => expect(calledCatalogWith("redmica")).toBe(true));

    expect(screen.getByTestId("selected-base-image")).not.toHaveTextContent(
      "library/redmine:6.1.4",
    );
  });

  it("OPB-REQ-F0703, 2026-09-01追加: 「実行」でstart()成功後、次の定期ポーリングを待たず" +
    "即座にGET /api/operations/statusを呼ぶ", async () => {
    render(InstanceCreateForm);
    await waitFor(() => expect(screen.getByRole("group", { name: "library/redmine" })).toBeInTheDocument());

    await fireEvent.click(screen.getByRole("button", { name: "6.1.4" }));
    await fireEvent.change(screen.getByLabelText("公開パス（relative-url-root）"), {
      target: { value: "/redmine-foo" },
    });
    await fireEvent.change(screen.getByLabelText("表示名"), {
      target: { value: "新規Redmine" },
    });
    await fireEvent.change(screen.getByLabelText("対象ホスト"), {
      target: { value: "host-a" },
    });
    await fireEvent.click(screen.getByRole("button", { name: "作成開始" }));

    await fireEvent.click(screen.getByRole("button", { name: "実行" }));

    await waitFor(() =>
      expect(
        vi.mocked(fetch).mock.calls.some(([url]) =>
          new URL(String(url), "http://localhost").pathname.endsWith("/api/operations/status"),
        ),
      ).toBe(true),
    );
  });
});
