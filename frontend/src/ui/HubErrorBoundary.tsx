import { Component, type ErrorInfo, type ReactNode } from "react";

type Props = {
  hubId: string;
  hubName: string;
  projectId: string;
  active: boolean;
  onHome: () => void;
  children: ReactNode;
};
type State = { error: Error | null; contextKey: string };

export class HubErrorBoundary extends Component<Props, State> {
  state: State = { error: null, contextKey: `${this.props.projectId}:${this.props.hubId}` };

  static getDerivedStateFromProps(props: Props, state: State): Partial<State> | null {
    const contextKey = `${props.projectId}:${props.hubId}`;
    return contextKey !== state.contextKey ? { error: null, contextKey } : null;
  }

  componentDidUpdate(previous: Props) {
    if (!previous.active && this.props.active && this.state.error) this.setState({ error: null });
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    console.error("AutoDub Hub render failure", {
      component: this.props.hubName,
      hub_id: this.props.hubId,
      project_id: this.props.projectId,
      message: error.message,
      stack: error.stack ?? null,
      component_stack: info.componentStack,
      timestamp: new Date().toISOString(),
    });
  }

  private retry = () => this.setState({ error: null });

  render() {
    if (!this.state.error) return this.props.children;
    return <section className="hub-error-fallback" role="alert" aria-live="assertive">
      <h2>Không thể tải khu vực {this.props.hubName}.</h2>
      <p>Dữ liệu hiển thị gặp lỗi khi khởi tạo. Các khu vực khác của Project vẫn có thể sử dụng.</p>
      <div className="render-actions">
        <button type="button" className="secondary-button" onClick={this.retry}>Thử tải lại</button>
        <button type="button" className="primary-button" onClick={this.props.onHome}>Về trang chủ</button>
      </div>
      <details><summary>Chi tiết lỗi</summary><code>{this.state.error.message}</code></details>
    </section>;
  }
}
