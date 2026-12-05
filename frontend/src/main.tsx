import { Component, StrictMode, type ReactNode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import "./styles.css";

/** 画面の部品が例外で止まったとき，白い画面にせず内容を表示する． */
class ErrorBoundary extends Component<{ children: ReactNode }, { error: string | null }> {
  state = { error: null as string | null };

  static getDerivedStateFromError(error: unknown) {
    return { error: error instanceof Error ? `${error.name}: ${error.message}` : String(error) };
  }

  render() {
    if (this.state.error === null) return this.props.children;
    return (
      <div className="fatal" data-testid="fatal">
        <h1>画面の表示に失敗しました</h1>
        <p>ブラウザを再読み込みしてください．直らない場合は，次の内容を開発者に伝えてください．</p>
        <pre>{this.state.error}</pre>
      </div>
    );
  }
}

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <ErrorBoundary>
      <App />
    </ErrorBoundary>
  </StrictMode>,
);
