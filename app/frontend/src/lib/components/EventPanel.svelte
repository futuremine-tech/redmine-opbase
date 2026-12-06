<script lang="ts">
  // EventPanel.svelte: eventsストアの内容を発生日時・種別・インスタンス・重要度・
  // イベント内容の5列テーブルで一覧表示する（2026-08-26、ユーザー指示により列順を変更。
  // 列見出し「種別」「インスタンス」はフィルタのラベルと表記を統一している）。
  // 列ヘッダクリックによる発生日時ソート、種別/インスタンス/重要度の<select>フィルタ
  // (AND条件、2026-08-26、ユーザー指示によりフィルタ順を変更)を持つ。
  // 対応要件: OPB-REQ-F0512, F0513, F0514, F0515, F0521
  //
  // hostプロップ（OPB-REQ-F0521）: 非nullの場合、fetchEventsのクエリへhostとして反映する。
  // hostはリアクティブなプロップで、マウント時（初回のリアクティブ実行）に加え、マウント後に
  // 値が変化した場合（サイドメニューでのHome⇄特定ホストの切り替え。Home.svelte自体は
  // 再マウントされずhostSelectionストアの値変化として伝播するため）も、その時点のフィルタ・
  // ソートを保持したまま即座にfetchEventsを呼び直す（2026-08-24追加）。以後（値に変化が無い間）は
  // stores/events.tsのstartPollingによるポーリング（Home.svelte側で開始）に委ねる。
  import { events, fetchEvents, type EventType, type EventSeverity } from "../../stores/events";

  export let host: string | null = null;

  let selectedType = "";
  let selectedSeverity = "";
  let selectedInstance = "";
  let order: "asc" | "desc" = "desc";

  // event_type内部値→表示ラベル変換（14-DESIGN「イベント種別・重要度の共通スキーマ」節）
  const eventTypeLabels: Record<EventType, string> = {
    system_log: "システムログ",
    redmine_log: "Redmineログ",
    auth: "認証警告",
    resource_threshold: "リソース警告",
    container: "コンテナ異常",
    process: "プロセス異常",
    job: "ジョブ実行",
    monitoring_error: "監視異常",
  };

  // severityは日本語ラベル変換せず値をそのまま表示するが、文字色をTailwindクラスで変える
  // （InstanceList.svelteの色分け慣習を踏襲、14-DESIGN 2026-08-24追加）
  const severityTextClass: Record<EventSeverity, string> = {
    critical: "text-red-400",
    warning: "text-yellow-400",
    info: "text-white",
  };

  // Home.test.ts等、値を一度も発行しないモックstoreが渡されるケースがあるため、
  // $eventsが未初期化(undefined)の間は空配列として扱う
  $: safeEvents = $events ?? [];

  // occurred_at（ISO8601、UTC）をJST（Asia/Tokyo）のYYYY/MM/DD HH:MM:SS形式へ変換する
  // （2026-08-26追加、ユーザー指摘: ISO表記のままでは読みにくい）。ロケール依存の書式
  // ゆらぎを避けるため、formatToPartsで各要素を取り出し手動で組み立てる。
  const occurredAtFormatter = new Intl.DateTimeFormat("en-US", {
    timeZone: "Asia/Tokyo",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hourCycle: "h23",
  });

  function formatOccurredAt(occurredAt: string): string {
    const parts = occurredAtFormatter.formatToParts(new Date(occurredAt));
    const get = (type: string) => parts.find((p) => p.type === type)?.value ?? "";
    return `${get("year")}/${get("month")}/${get("day")} ${get("hour")}:${get("minute")}:${get("second")}`;
  }

  $: instanceOptions = Array.from(
    new Map(
      safeEvents
        .filter((e) => e.instance_key !== null)
        .map((e) => [e.instance_key as string, e.instance_display_name ?? e.instance_key ?? ""]),
    ).entries(),
  );

  function currentParams(): {
    host?: string;
    instance?: string;
    type?: string;
    severity?: string;
    order: "asc" | "desc";
  } {
    return {
      ...(host !== null ? { host } : {}),
      ...(selectedInstance !== "" ? { instance: selectedInstance } : {}),
      ...(selectedType !== "" ? { type: selectedType } : {}),
      ...(selectedSeverity !== "" ? { severity: selectedSeverity } : {}),
      order,
    };
  }

  function onTypeChange(e: Event): void {
    selectedType = (e.target as HTMLSelectElement).value;
    void fetchEvents(currentParams());
  }

  function onSeverityChange(e: Event): void {
    selectedSeverity = (e.target as HTMLSelectElement).value;
    void fetchEvents(currentParams());
  }

  function onInstanceChange(e: Event): void {
    selectedInstance = (e.target as HTMLSelectElement).value;
    void fetchEvents(currentParams());
  }

  function toggleSort(): void {
    order = order === "desc" ? "asc" : "desc";
    void fetchEvents(currentParams());
  }

  // hostの変化を明示的に参照し、Svelteのリアクティブ依存として追跡させる（2026-08-24追加）。
  // このブロックはコンポーネント初期化時に1回（従来のonMount相当）、以後hostが変化するたびに
  // 実行される。フィルタ/ソート変更は各on:changeハンドラが個別にfetchEventsを呼ぶため、
  // ここではhostのみを依存とする。
  $: {
    host;
    void fetchEvents(currentParams());
  }
</script>

<div data-testid="event-panel" data-host={host ?? ""} class="flex h-full flex-col">
  <div class="flex flex-wrap items-center gap-3 border-b border-gray-700 bg-gray-900 px-3 py-2 text-xs text-gray-300">
    <label class="flex items-center gap-1">
      種別
      <select
        data-testid="filter-type"
        class="rounded bg-gray-800 px-2 py-1 text-gray-200"
        value={selectedType}
        on:change={onTypeChange}
      >
        <option value="">すべて</option>
        {#each Object.entries(eventTypeLabels) as [type, label] (type)}
          <option value={type}>{label}</option>
        {/each}
      </select>
    </label>
    <label class="flex items-center gap-1">
      インスタンス
      <select
        data-testid="filter-instance"
        class="rounded bg-gray-800 px-2 py-1 text-gray-200"
        value={selectedInstance}
        on:change={onInstanceChange}
      >
        <option value="">すべて</option>
        {#each instanceOptions as [key, label] (key)}
          <option value={key}>{label}</option>
        {/each}
      </select>
    </label>
    <label class="flex items-center gap-1">
      重要度
      <select
        data-testid="filter-severity"
        class="rounded bg-gray-800 px-2 py-1 text-gray-200"
        value={selectedSeverity}
        on:change={onSeverityChange}
      >
        <option value="">すべて</option>
        <option value="critical">critical</option>
        <option value="warning">warning</option>
        <option value="info">info</option>
      </select>
    </label>
  </div>
  <div class="flex-1 overflow-y-auto">
    <table class="w-full text-left text-sm text-gray-300">
      <thead class="sticky top-0 bg-gray-900 text-xs uppercase text-gray-400">
        <tr>
          <th class="px-3 py-2">
            <button
              type="button"
              data-testid="sort-occurred-at"
              on:click={toggleSort}
              class="cursor-pointer font-medium uppercase text-gray-400 hover:text-gray-200"
            >
              発生日時
            </button>
          </th>
          <th class="px-3 py-2">種別</th>
          <th class="px-3 py-2">インスタンス</th>
          <th class="px-3 py-2">重要度</th>
          <th class="px-3 py-2">イベント内容</th>
        </tr>
      </thead>
      <tbody>
        {#each safeEvents as event (event.id)}
          <tr data-testid="event-row" class="border-b border-gray-700">
            <td data-testid="occurred-at-cell" class="px-3 py-2">{formatOccurredAt(event.occurred_at)}</td>
            <td data-testid="type-cell" class="px-3 py-2">{eventTypeLabels[event.event_type]}</td>
            <td data-testid="instance-cell" class="px-3 py-2">{event.instance_display_name ?? ""}</td>
            <td data-testid="severity-cell" class="px-3 py-2 {severityTextClass[event.severity]}">
              {event.severity}
            </td>
            <td data-testid="message-cell" class="px-3 py-2">{event.message}</td>
          </tr>
        {/each}
      </tbody>
    </table>
  </div>
</div>
