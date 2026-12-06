// VersionTagPicker の単体テスト
// 対応要件: OPB-REQ-F0013（2026-09-03全面改訂）
//
// VersionTagPicker.svelte（新設、VersionTagCombobox.svelteを置き換え。
// 17-DESIGN-version-selection-filter.md参照）の想定する仕様（STEP4実装の仕様）:
//   - props: `groups: { repo: string; has_latest: boolean; semver_tags: string[];
//     nonsemver_tags: string[] }[]`（呼び出し元でソート済みのデータを渡す前提。本コンポーネント
//     自身はソートを行わない）、`selected: string | null`（"repo:tag"、controlled）、
//     `onSelect: (repo, tag) => void`
//   - 画面全体で共通の3段階コントロール（role="button"、アクセシブルネームが段階ラベル文言、
//     `aria-pressed`で現在の段階を示す）を持つ。既定は第1段階
//   - 各リポジトリはrole="group"（アクセシブルネーム=repo名）としてグループ化して描画し、
//     見出しのtitle属性にリポジトリの説明（公式/futuremine）を持つ
//   - 各段階の母集合: 第1・第2段階はsemver_tagsのみ、第3段階はsemver_tags+nonsemver_tags
//   - 検索欄が空の間は母集合の先頭からSTAGE_CAP（[5, 10, 10]）件を表示し、超過があれば
//     「+N件」を表示する。latestはhas_latestがtrueの場合、常に先頭・カウント対象外で表示する
//   - 検索欄（role="textbox"）へ入力すると、現在の段階の母集合内でのみ部分一致絞り込みする
//     （段階を越えて検索されない、キャップなし）。一致0件なら「一致する候補がありません」
//   - 候補（`latest`含む）はrole="button"としてクリック可能。クリックで
//     `onSelect(repo, tag)`を呼ぶ。`selected === "repo:tag"`の候補はaria-pressed="true"

import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, within } from "@testing-library/svelte";
import VersionTagPicker from "./VersionTagPicker.svelte";

const twoRepoGroups = [
  {
    repo: "library/redmine",
    has_latest: true,
    semver_tags: ["6.1.4", "6.1.3", "6.1.2", "6.1.1", "6.1.0", "6.0.5", "5.1.2"],
    nonsemver_tags: ["6.1.4-bookworm", "6.1.4-alpine", "alpine"],
  },
  {
    repo: "futuremine/redmine",
    has_latest: false,
    semver_tags: ["7.0.1", "7.0.0"],
    nonsemver_tags: ["7.0.1-bookworm"],
  },
];

function repoGroup(repo: string) {
  return screen.getByRole("group", { name: repo });
}

describe("VersionTagPicker", () => {
  it("OPB-REQ-F0013: 3段階コントロールが表示され、既定で第1段階（比較的新しい）が" +
    "アクティブになっている", () => {
    render(VersionTagPicker, { groups: twoRepoGroups });

    expect(
      screen.getByRole("button", { name: "比較的新しい" }),
    ).toHaveAttribute("aria-pressed", "true");
    expect(
      screen.getByRole("button", { name: "全セマンティック（X.X.X）" }),
    ).toHaveAttribute("aria-pressed", "false");
    expect(
      screen.getByRole("button", { name: "OS別タグも含む" }),
    ).toHaveAttribute("aria-pressed", "false");
  });

  it("OPB-REQ-F0013: 見出しは生のrepo名で表示され、role=groupとしてグループ化される", () => {
    render(VersionTagPicker, { groups: twoRepoGroups });

    expect(repoGroup("library/redmine")).toBeInTheDocument();
    expect(repoGroup("futuremine/redmine")).toBeInTheDocument();
  });

  it("OPB-REQ-F0013: 第1段階（既定）は各リポジトリについてsemver_tagsを新しい順に5件のみ" +
    "表示し、latestを先頭に固定表示する（has_latestがtrueの場合）", () => {
    render(VersionTagPicker, { groups: twoRepoGroups });

    const group = repoGroup("library/redmine");
    const buttons = within(group)
      .getAllByRole("button")
      .map((el) => el.textContent?.trim());
    expect(buttons).toEqual(["latest", "6.1.4", "6.1.3", "6.1.2", "6.1.1", "6.1.0"]);
  });

  it("OPB-REQ-F0013: has_latestがfalseのリポジトリはlatest候補を表示しない", () => {
    render(VersionTagPicker, { groups: twoRepoGroups });

    const group = repoGroup("futuremine/redmine");
    expect(within(group).queryByRole("button", { name: "latest" })).not.toBeInTheDocument();
  });

  it("OPB-REQ-F0013: 第1段階で母集合が5件を超える場合、超過件数を示す" +
    "（library/redmineのsemver_tagsは7件のため+2件）", () => {
    render(VersionTagPicker, { groups: twoRepoGroups });

    const group = repoGroup("library/redmine");
    expect(within(group).getByText(/\+2件/)).toBeInTheDocument();
  });

  it("OPB-REQ-F0013: 第2段階へ切り替えると、semver_tags全件（既定10件まで）が表示され、" +
    "第1段階で見えていた候補が除外されない（包含関係）", async () => {
    render(VersionTagPicker, { groups: twoRepoGroups });

    await fireEvent.click(screen.getByRole("button", { name: "全セマンティック（X.X.X）" }));

    const group = repoGroup("library/redmine");
    const buttons = within(group)
      .getAllByRole("button")
      .map((el) => el.textContent?.trim());
    expect(buttons).toEqual([
      "latest",
      "6.1.4",
      "6.1.3",
      "6.1.2",
      "6.1.1",
      "6.1.0",
      "6.0.5",
      "5.1.2",
    ]);
    expect(within(group).queryByText(/件$/)).not.toBeInTheDocument();
  });

  it("OPB-REQ-F0013: 第3段階へ切り替えると、非セマンティックバージョンも母集合に含まれる" +
    "（第1・第2段階の候補が除外されない）", async () => {
    render(VersionTagPicker, { groups: twoRepoGroups });

    await fireEvent.click(screen.getByRole("button", { name: "OS別タグも含む" }));

    const group = repoGroup("library/redmine");
    const buttons = within(group)
      .getAllByRole("button")
      .map((el) => el.textContent?.trim());
    // 母集合は semver_tags(7件) + nonsemver_tags(3件) = 10件、既定キャップも10件のため
    // 超過なしですべて表示される
    expect(buttons).toEqual([
      "latest",
      "6.1.4",
      "6.1.3",
      "6.1.2",
      "6.1.1",
      "6.1.0",
      "6.0.5",
      "5.1.2",
      "6.1.4-bookworm",
      "6.1.4-alpine",
      "alpine",
    ]);
  });

  it("OPB-REQ-F0013: 検索欄への入力は、現在の段階が対象とする母集合内でのみ絞り込む" +
    "（第1・第2段階のままでは非セマンティックバージョンは検索結果に出てこない。" +
    "latestは検索文字列に関わらず常に先頭固定表示のため結果に残る）", async () => {
    render(VersionTagPicker, { groups: twoRepoGroups });

    await fireEvent.input(screen.getByRole("textbox"), { target: { value: "6.1.4" } });

    const group = repoGroup("library/redmine");
    const buttons = within(group)
      .getAllByRole("button")
      .map((el) => el.textContent?.trim());
    // "6.1.4-bookworm"・"6.1.4-alpine"は非セマンティックバージョンのため、
    // 第1段階のままでは検索結果に含まれない
    expect(buttons).toEqual(["latest", "6.1.4"]);
  });

  it("OPB-REQ-F0013: 第3段階では検索が非セマンティックバージョンにもヒットする" +
    "（latestは検索文字列に関わらず常に先頭固定表示のため結果に残る）", async () => {
    render(VersionTagPicker, { groups: twoRepoGroups });

    await fireEvent.click(screen.getByRole("button", { name: "OS別タグも含む" }));
    await fireEvent.input(screen.getByRole("textbox"), { target: { value: "bookworm" } });

    const group = repoGroup("library/redmine");
    const buttons = within(group)
      .getAllByRole("button")
      .map((el) => el.textContent?.trim());
    expect(buttons).toEqual(["latest", "6.1.4-bookworm"]);
  });

  it("OPB-REQ-F0013: 検索欄への入力で母集合内に一致が0件の場合、" +
    "「一致する候補がありません」と表示する", async () => {
    render(VersionTagPicker, { groups: twoRepoGroups });

    await fireEvent.input(screen.getByRole("textbox"), { target: { value: "存在しない" } });

    const group = repoGroup("library/redmine");
    expect(within(group).getByText("一致する候補がありません")).toBeInTheDocument();
  });

  it("OPB-REQ-F0013: 候補をクリックするとonSelect(repo, tag)が呼ばれる", async () => {
    const onSelect = vi.fn();
    render(VersionTagPicker, { groups: twoRepoGroups, onSelect });

    await fireEvent.click(within(repoGroup("library/redmine")).getByRole("button", { name: "6.1.4" }));

    expect(onSelect).toHaveBeenCalledWith("library/redmine", "6.1.4");
  });

  it("OPB-REQ-F0013: selectedプロパティと一致する候補のみaria-pressed=trueになる" +
    "（単一選択）", () => {
    render(VersionTagPicker, { groups: twoRepoGroups, selected: "library/redmine:6.1.4" });

    expect(
      within(repoGroup("library/redmine")).getByRole("button", { name: "6.1.4" }),
    ).toHaveAttribute("aria-pressed", "true");
    expect(
      within(repoGroup("library/redmine")).getByRole("button", { name: "6.1.3" }),
    ).toHaveAttribute("aria-pressed", "false");
  });

  it("OPB-REQ-F0013: リポジトリ見出しに公式/futuremineの説明がtitle属性で" +
    "表示される", () => {
    render(VersionTagPicker, {
      groups: [
        { repo: "library/redmine", has_latest: true, semver_tags: [], nonsemver_tags: [] },
        { repo: "futuremine/redmine", has_latest: false, semver_tags: [], nonsemver_tags: [] },
        { repo: "redmica/redmica", has_latest: true, semver_tags: [], nonsemver_tags: [] },
        { repo: "futuremine/redmica", has_latest: false, semver_tags: [], nonsemver_tags: [] },
      ],
    });

    expect(repoGroup("library/redmine")).toHaveAttribute("title", "公式イメージです");
    expect(repoGroup("redmica/redmica")).toHaveAttribute("title", "公式イメージです");
    expect(repoGroup("futuremine/redmine")).toHaveAttribute(
      "title",
      "OSのセキュリティパッチ、必要に応じてpandocの同梱などを実施しています",
    );
    expect(repoGroup("futuremine/redmica")).toHaveAttribute(
      "title",
      "OSのセキュリティパッチ、必要に応じてpandocの同梱などを実施しています",
    );
  });
});
