/**
 * 与本地分析服务的 WebSocket 连接：发送事件、接收推荐，断线自动重连。
 * 这部分不依赖 Overwolf，可以在普通浏览器里测试。
 */
import type { GameEvent, ServerMessage } from "./protocol";

export class ServiceConnection {
  private ws: WebSocket | null = null;
  private queue: GameEvent[] = []; // 断线期间的事件先排队，重连后补发（快照式事件，补发是安全的）

  constructor(
    private readonly url = "ws://127.0.0.1:8765/ws",
    private readonly onMessage: (msg: ServerMessage) => void = () => {},
  ) {}

  connect(): void {
    this.ws = new WebSocket(this.url);
    this.ws.onopen = () => {
      for (const ev of this.queue.splice(0)) this.ws?.send(JSON.stringify(ev));
    };
    this.ws.onmessage = (e) => this.onMessage(JSON.parse(e.data as string) as ServerMessage);
    this.ws.onclose = () => setTimeout(() => this.connect(), 1000);
  }

  send(ev: GameEvent): void {
    if (this.ws?.readyState === WebSocket.OPEN) this.ws.send(JSON.stringify(ev));
    else this.queue.push(ev);
  }
}
