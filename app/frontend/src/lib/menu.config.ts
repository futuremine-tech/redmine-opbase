// menu.config.ts: メニュー項目定義（表示順の単一の真実源）
// 対応要件: OPB-REQ-F0402, OPB-REQ-F0405

export interface MenuItem {
  id: string;
  label: string;
  path: string;
}

export const menuItems: MenuItem[] = [{ id: "home", label: "Home", path: "/" }];
