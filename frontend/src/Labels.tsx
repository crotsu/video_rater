import { useState } from "react";
import type { Label, LabelApi } from "./api";
import type { Ask } from "./App";

/** 採点画面で使う，押すたびに付け外しする選択欄（タグ，名前）． */
export function LabelPicker(props: {
  title: string; // 例：「タグ」
  testid: string; // 例：「tag」
  labels: Label[];
  selected: number[];
  single?: boolean; // 1つだけ選べる（ジャンル）．別のものを押すと入れ替わる
  onChange: (ids: number[]) => void;
  onAdd: (name: string) => Promise<void>; // 追加して，この動画に付ける
}) {
  const { title, testid, labels, selected } = props;
  const [text, setText] = useState<string | null>(null); // null は入力欄を閉じている

  const toggle = (id: number) =>
    props.onChange(selected.includes(id)
      ? selected.filter((x) => x !== id)
      : props.single ? [id] : [...selected, id].sort((a, b) => a - b));

  const add = async () => {
    const name = (text ?? "").trim();
    if (!name) return;
    try {
      await props.onAdd(name);
      setText(null);
    } catch {
      /* 失敗の内容は呼び出し側が表示する．入力は残す */
    }
  };

  return (
    <>
      <div className={`field kind-${testid}`} role="group" aria-label={title}
        title={props.single ? "1つだけ選べます．もう一度押すと外れます" : "複数選べます．押すたびに付け外しします"}>
        <span className="side-heading" data-testid={`${testid}-heading`}>{title}</span>
        <div className="label-picker" data-testid={`${testid}s`}>
          {labels.map((l) => {
            const on = selected.includes(l.id);
            return (
              <button type="button" key={l.id} className={on ? "label-toggle on" : "label-toggle"}
                aria-pressed={on} data-testid={`${testid}-toggle`} onClick={() => toggle(l.id)}>
                {l.name}
              </button>
            );
          })}
          {labels.length === 0 && <span className="muted">（まだありません）</span>}
          <button type="button" className="ghost" data-testid={`open-new-${testid}`}
            onClick={() => setText(text === null ? "" : null)}>
            {text === null ? "＋ 追加" : "やめる"}
          </button>
        </div>
      </div>
      {text !== null && (
        <div className="row">
          <input type="text" value={text} placeholder={`新しい${title}`} autoFocus
            data-testid={`new-${testid}`}
            onChange={(e) => setText(e.target.value)}
            onKeyDown={(e) => {
              if (e.nativeEvent.isComposing) return;
              if (e.key === "Enter") { e.preventDefault(); void add(); }
              // Esc で追加をやめて欄を閉じる（そのあと再生位置のショートカットが効く）
              if (e.key === "Escape") { e.preventDefault(); setText(null); }
            }} />
          <button type="button" onClick={() => void add()} data-testid={`add-${testid}`}>追加</button>
        </div>
      )}
    </>
  );
}

/** 管理画面で使う，追加・名前の変更・削除・並べ替えの一覧（タグ，名前）． */
export function LabelEditor(props: {
  title: string;
  testid: string;
  labels: Label[];
  api: LabelApi;
  ask: Ask; // 確認の問い合わせ
  run: (action: () => Promise<string | void>) => Promise<void>; // 失敗を画面に表示する
  onChanged: () => Promise<void>;
}) {
  const { title, testid, labels } = props;
  const [newName, setNewName] = useState("");
  const [editing, setEditing] = useState<{ id: number; name: string } | null>(null);
  const [drag, setDrag] = useState<number | null>(null); // 掴んでいる行の位置
  const [drop, setDrop] = useState<number | null>(null); // 落とす位置（この番号の前）

  const act = (action: () => Promise<unknown>) =>
    void props.run(async () => {
      await action();
      await props.onChanged();
    });

  // from 番目を，to 番目の前（to が件数なら末尾）へ移す
  const place = (from: number, to: number) => {
    const ids = labels.map((l) => l.id);
    if (from < 0 || from >= ids.length || to < 0 || to > ids.length) return;
    if (to === from || to === from + 1) return; // 同じ場所
    const [moved] = ids.splice(from, 1);
    ids.splice(to > from ? to - 1 : to, 0, moved);
    act(() => props.api.order(ids));
  };
  // 使っている動画があれば，確かめてから，動画から外して削除する
  const remove = (l: Label) => {
    if (l.video_count === 0) return act(() => props.api.remove(l.id));
    props.ask({
      title: `${title}「${l.name}」を削除しますか？`,
      message: `${l.video_count} 本の動画に付いています．削除すると，それらの動画から外れます．` +
        "得点とメモは変わりません．元には戻せません．",
      confirm: "削除する",
      onConfirm: () => act(() => props.api.remove(l.id, true)),
    });
  };
  const finishDrag = (commit: boolean) => {
    if (commit && drag !== null && drop !== null) place(drag, drop);
    setDrag(null);
    setDrop(null);
  };

  return (
    <section className="panel">
      <h2>{title}</h2>
      <p className="muted small">
        行をマウスで掴んで上下に動かすと，並べ替えられます（↑↓でも動かせます）．
        この順で，採点画面のボタンと一覧の絞り込みに並びます．
      </p>
      <ul className="label-list">
        {labels.map((l, i) => (
          <li key={l.id} data-testid={`${testid}-row`}
            className={[
              drag === i ? "dragging" : "",
              drag !== null && drop === i && drop !== drag && drop !== drag + 1 ? "drop-before" : "",
              drag !== null && drop === i + 1 && i === labels.length - 1 && drop !== drag + 1 ? "drop-after" : "",
            ].join(" ").trim()}
            draggable={editing?.id !== l.id}
            onDragStart={(e) => {
              e.dataTransfer.effectAllowed = "move";
              e.dataTransfer.setData("text/plain", String(l.id));
              setDrag(i);
            }}
            onDragOver={(e) => {
              if (drag === null) return;
              e.preventDefault();
              e.dataTransfer.dropEffect = "move";
              const box = e.currentTarget.getBoundingClientRect();
              setDrop(e.clientY < box.top + box.height / 2 ? i : i + 1);
            }}
            onDrop={(e) => { e.preventDefault(); finishDrag(true); }}
            onDragEnd={() => finishDrag(false)}>
            <span className="grip" aria-hidden="true" title="掴んで移動">⠿</span>
            <button type="button" className="ghost move" disabled={i === 0} aria-label={`${l.name} を上へ`}
              title="上へ" data-testid={`${testid}-up`} onClick={() => place(i, i - 1)}>↑</button>
            <button type="button" className="ghost move" disabled={i === labels.length - 1}
              aria-label={`${l.name} を下へ`} title="下へ" data-testid={`${testid}-down`}
              onClick={() => place(i, i + 2)}>↓</button>
            {editing?.id === l.id ? (
              <>
                <input type="text" value={editing.name} autoFocus
                  onChange={(e) => setEditing({ id: l.id, name: e.target.value })} />
                <button type="button" onClick={() => act(async () => {
                  await props.api.rename(l.id, editing.name);
                  setEditing(null);
                })}>保存</button>
                <button type="button" className="ghost" onClick={() => setEditing(null)}>やめる</button>
              </>
            ) : (
              <>
                <span className="name">{l.name}</span>
                <span className="muted">{l.video_count} 本</span>
                <button type="button" className="ghost"
                  onClick={() => setEditing({ id: l.id, name: l.name })}>名前を変える</button>
                <button type="button" className="ghost" data-testid={`${testid}-delete`}
                  onClick={() => remove(l)}>削除</button>
              </>
            )}
          </li>
        ))}
      </ul>
      <div className="row">
        <input type="text" value={newName} placeholder={`新しい${title}`} data-testid={`manage-new-${testid}`}
          onChange={(e) => setNewName(e.target.value)} />
        <button type="button" disabled={!newName.trim()} data-testid={`manage-add-${testid}`}
          onClick={() => act(async () => {
            await props.api.add(newName);
            setNewName("");
          })}>追加</button>
      </div>
    </section>
  );
}
