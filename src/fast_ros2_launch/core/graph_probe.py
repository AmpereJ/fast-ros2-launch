"""用 ROS 系统 Python 运行的只读图探针。stdin 接收选择，stdout 发 JSON 行。"""

from __future__ import annotations

import json
import math
import os
import select
import sys
import time


def _endpoints(items, own):
    rows = []
    for item in items:
        if item.node_name == own:
            continue
        name = item.node_namespace.rstrip("/") + "/" + item.node_name
        qos = item.qos_profile
        rows.append(f"{name}  ·  {qos.reliability.name} / {qos.durability.name}")
    return sorted(rows)


def graph_snapshot(node) -> dict:
    """从 rclpy 节点枚举话题与端点，不计探针自身；发现变化时下一轮重试。"""
    topics = {}
    for name, types in sorted(node.get_topic_names_and_types()):
        pubs = _endpoints(node.get_publishers_info_by_topic(name), node.get_name())
        subs = _endpoints(node.get_subscriptions_info_by_topic(name), node.get_name())
        if pubs or subs:
            topics[name] = {"types": sorted(types), "pub": pubs, "sub": subs}
    return topics


def service_snapshot(node) -> dict:
    """按服务名汇总已发现的客户端与提供方，只读图元数据，不发请求。"""
    entries = {}
    queries = (
        ("client", node.get_client_names_and_types_by_node),
        ("server", node.get_service_names_and_types_by_node),
    )
    for name, ns in sorted(set(node.get_node_names_and_namespaces())):
        if name == node.get_name():
            continue
        for key, query in queries:
            try:
                endpoints = query(name, ns)
            except Exception as exc:
                if not isinstance(exc, RuntimeError) and type(exc).__name__ != "NodeNameNonExistentError":
                    raise
                continue  # 两次查询之间节点可能退出。
            for service, types in endpoints:
                entry = entries.setdefault(service, {"types": set(), "client": [], "server": []})
                entry["types"].update(types)
                entry[key].append(ns.rstrip("/") + "/" + name)
    for entry in entries.values():
        entry["types"] = sorted(entry["types"])
    return dict(sorted(entries.items()))


class _Sample:
    def __init__(self):
        self.start = time.monotonic()
        self.count = self.received = self.size = 0
        self.last = None
        self.preview = ""
        self.scan = None
        self.error = ""
        self.message_type = None

    def receive(self, raw):
        self.count += 1
        self.received += 1
        self.size += len(raw)
        self.last = raw

    def report(self, now):
        elapsed = max(now - self.start, 0.001)
        if self.last is not None:
            if len(self.last) > 16384:
                self.preview = f"大消息 {len(self.last):,} 字节，仅统计速率"
            else:
                try:
                    from rclpy.serialization import deserialize_message
                    from rosidl_runtime_py.convert import message_to_yaml

                    msg = deserialize_message(self.last, self.message_type)
                    if os.environ.get("FRL_LITE_SCAN") and type(msg).__name__ == "LaserScan":
                        stride = max(1, math.ceil(len(msg.ranges) / 720))
                        values = [round(r, 3) if math.isfinite(r) and msg.range_min <= r <= msg.range_max
                                  else None for r in msg.ranges[::stride]]
                        if math.isfinite(msg.angle_min) and math.isfinite(msg.angle_increment):
                            self.scan = [msg.angle_min, msg.angle_increment * stride, values]
                    self.preview = message_to_yaml(msg, truncate_length=256)[:4096]
                except Exception as exc:
                    self.preview = f"预览失败：{exc}"
            self.last = None
        data = dict(
            hz=self.received / elapsed,
            kb=self.size / elapsed / 1024,
            count=self.count,
            preview=self.preview,
            error=self.error,
        )
        if self.scan:
            data["scan"] = self.scan
        self.start = now
        self.received = self.size = 0
        return data


def _run(node):
    import rclpy
    from rclpy.qos import qos_profile_sensor_data
    from rosidl_runtime_py.utilities import get_message

    subscription = None
    sample = _Sample()
    target = ""
    active = None
    deadline = 0
    while rclpy.ok():
        rclpy.spin_once(node, timeout_sec=0.05)
        if select.select([sys.stdin], [], [], 0)[0]:
            line = sys.stdin.readline()
            if not line:
                return
            target = json.loads(line)
            deadline = 0
        now = time.monotonic()
        if now < deadline:
            continue
        deadline = now + 1
        graph = graph_snapshot(node)
        types = graph.get(target, {}).get("types", [])
        if (target, types) != active:
            if subscription is not None:
                node.destroy_subscription(subscription)
                subscription = None
            active = (target, types)
            sample = _Sample()
            if target and len(types) == 1:
                try:
                    sample.message_type = get_message(types[0])
                    subscription = node.create_subscription(
                        sample.message_type, target, sample.receive, qos_profile_sensor_data, raw=True
                    )
                except Exception as exc:
                    sample.error = f"无法订阅，请检查消息包或重新连接：{exc}"
            elif target:
                sample.error = "同名话题存在多种类型" if types else "等待话题重新出现"
        print(
            json.dumps(
                dict(
                    graph=graph,
                    services=service_snapshot(node),
                    target=target,
                    sample=sample.report(now),
                    domain=os.environ.get("ROS_DOMAIN_ID", "0"),
                )
            ),
            flush=True,
        )


if __name__ == "__main__":
    try:
        import rclpy

        rclpy.init(args=[])
        node = rclpy.create_node(
            f"_frl_monitor_{os.getpid()}", enable_rosout=False, start_parameter_services=False
        )
        try:
            _run(node)
        finally:
            node.destroy_node()
            rclpy.try_shutdown()
    except Exception as exc:
        print(json.dumps({"error": str(exc)}), flush=True)
