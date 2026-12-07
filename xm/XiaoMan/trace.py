#!/usr/bin/env python3
"""使用标准库离线读取 XiaoMan schema-1 Trace 原记录和原始字节。"""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import sys

# 宿主可选读取预算；完整记录没有固定的大小或数量上限。
MAX_JSON = None
MAX_RECORDS = None
MAX_INDEXED_BYTES = None
MAX_BODY = None
RELATION = "recorded host observation; not JavaScript data-flow proof"


class TraceError(ValueError):
    """An unsupported, incomplete or inconsistent Trace input."""


READ_ERRORS = (TraceError, OSError, UnicodeError, KeyError, TypeError, RecursionError)


def require(condition, message):
    if not condition:
        raise TraceError(message)


def decimal(value, label):
    require(isinstance(value, str) and re.fullmatch(r"[0-9]+", value) is not None,
            f"{label}: expected decimal string")
    require(len(value) <= 40, f"{label}: integer too large")
    return int(value)


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, f"duplicate JSON key: {key!r}")
        result[key] = value
    return result


def invalid_constant(value):
    raise TraceError(f"invalid JSON constant: {value}")


def parse(data, label):
    try:
        result = json.loads(data, object_pairs_hook=unique_object,
                            parse_constant=invalid_constant)
    except (ValueError, UnicodeError, RecursionError) as error:
        raise TraceError(f"{label}: {error}") from error
    require(isinstance(result, dict), f"{label}: expected JSON object")
    return result


def reference(value):
    require(isinstance(value, dict) and set(value) == {"run", "producer", "seq"},
            "invalid EventRef")
    require(isinstance(value["run"], str) and bool(value["run"]), "invalid run")
    require(decimal(value["producer"], "producer") > 0, "invalid producer")
    require(decimal(value["seq"], "seq") > 0, "invalid sequence")
    return value["run"], value["producer"], value["seq"]


def emit(value):
    # ASCII JSON 转义保留孤立 UTF-16 代理单元，避免终端编码损失。
    print(json.dumps(value, ensure_ascii=True, indent=2, allow_nan=False))


class Trace:
    def __init__(self, root, *, diagnostic=False):
        self.root = Path(root).resolve(strict=True)
        require(self.root.is_dir(), "Trace root is not a directory")
        self.diagnostic = diagnostic
        self.issues = []
        self.complete = False
        self.index_scan_complete = False
        self.records = []
        self.by_event = {}
        self.indexed_bytes = 0
        self.expected_records = None
        self.dropped = 0
        self.write_failed = 0
        self.finished = False
        self.sequence_gaps = 0
        self.producer_ends = None
        self.session = self.read_json("session.json")
        require(type(self.session.get("schema")) is int and self.session["schema"] == 1,
                "unsupported session schema")
        self.run = self.session.get("run")
        require(isinstance(self.run, str) and bool(self.run), "missing session run")
        self.manifest = None
        try:
            self.manifest = self.read_json("manifest.json")
        except READ_ERRORS as error:
            if not diagnostic:
                raise
            self.problem("manifest", error, file="manifest.json")
        manifest_complete = False
        if self.manifest is not None:
            # 可读取的其它会话或未知版本清单不能证明当前会话记录有效。
            require(type(self.manifest.get("schema")) is int and self.manifest["schema"] == 1,
                    "unsupported manifest schema")
            require(self.manifest.get("run") == self.run, "session/manifest run mismatch")
            manifest_complete = (self.manifest.get("complete") is True
                                 and "failure" in self.manifest and self.manifest["failure"] is None)
            if self.manifest.get("loss_policy") == "best_effort":
                self.dropped = decimal(self.manifest.get("dropped"), "dropped")
                self.write_failed = decimal(self.manifest.get("write_failed"), "write_failed")
                self.finished = self.manifest.get("finished") is True
                require(not manifest_complete or self.dropped + self.write_failed == 0,
                        "complete manifest declares lost records")
                ends = self.manifest.get("producer_sequences")
                require(isinstance(ends, dict), "missing accepted producer sequences")
                self.producer_ends = {}
                for producer, sequence in ends.items():
                    require(decimal(producer, "producer") > 0, "invalid producer identity")
                    self.producer_ends[producer] = decimal(sequence, "accepted producer sequence")
            else:
                self.finished = manifest_complete
            readable_loss = (self.finished and self.dropped + self.write_failed > 0
                             and self.manifest.get("failure") is None)
            if not manifest_complete and not readable_loss:
                require(diagnostic, "Trace not complete: finish failed or was not recorded")
                self.problem("manifest", "Trace not complete: finish failed or was not recorded",
                             file="manifest.json")
            try:
                self.expected_records = decimal(self.manifest.get("events"), "manifest events")
                require(MAX_RECORDS is None or self.expected_records <= MAX_RECORDS,
                        f"record limit exceeded: declared={self.expected_records}; limit={MAX_RECORDS}")
            except READ_ERRORS as error:
                if not diagnostic:
                    raise
                self.problem("manifest", error, file="manifest.json")
        self.read_records()
        self.complete = manifest_complete and not self.issues

    def problem(self, stage, error, **location):
        issue = {"stage": stage, "message": str(error), **location}
        self.issues.append(issue)
        self.complete = False
        return issue

    def diagnostic_status(self):
        manifest = self.manifest or {}
        failure = manifest.get("failure")
        return {"mode": "diagnostic", "complete": self.complete,
                "manifest_complete": (manifest.get("complete")
                                      if type(manifest.get("complete")) is bool else None),
                "failure": failure if isinstance(failure, str) else None,
                "declared_records": self.expected_records,
                "verified_records": len(self.records),
                "last_verified_write_seq": (self.records[-1]["index"]["write_seq"]
                                            if self.records else None),
                "index_scan_complete": self.index_scan_complete, "issues": self.issues,
                "validation": "contiguous indexed payloads only; no record reconstruction; "
                              "body/blob bytes checked when selected"}

    def read_records(self):
        file_ends = {}
        producer_sequences = {}
        order_offset = 0
        index = None
        try:
            with self.path("order.jsonl").open("rb") as order:
                while True:
                    order_offset = order.tell()
                    index = None
                    line = order.readline(-1 if MAX_JSON is None else MAX_JSON + 1)
                    require(MAX_JSON is None or len(line) <= MAX_JSON,
                            f"order line exceeds limit: offset={order_offset}; bytes={len(line)}; limit={MAX_JSON}")
                    if not line:
                        self.index_scan_complete = True
                        break
                    require(line.endswith(b"\n"), f"truncated order line: offset={order_offset}; bytes={len(line)}")
                    require(MAX_RECORDS is None or len(self.records) < MAX_RECORDS,
                            f"record limit exceeded: observed={len(self.records)}; limit={MAX_RECORDS}")
                    index = parse(line, "order.jsonl")
                    row = self.read_record(index, file_ends, producer_sequences)
                    length = decimal(index["length"], "length")
                    require(MAX_INDEXED_BYTES is None or self.indexed_bytes + length <= MAX_INDEXED_BYTES,
                            f"indexed payload byte limit exceeded: preceding={self.indexed_bytes}; next={length}; limit={MAX_INDEXED_BYTES}")
                    # 索引、原内容、身份和因果引用全部核过后才提交记录。
                    event = reference(index["event"])
                    file_ends[index["file"]] = decimal(index["offset"], "offset") + length
                    producer_sequences[event[1]] = int(event[2])
                    self.indexed_bytes += length
                    self.records.append(row)
                    self.by_event[event] = row
        except READ_ERRORS as error:
            if not self.diagnostic:
                raise
            location = {"file": "order.jsonl", "offset": order_offset,
                        "next_write_seq": str(len(self.records) + 1)}
            if index is not None and isinstance(index.get("file"), str):
                location["payload_file"] = index["file"]
            self.problem("record", error, **location)
        if self.expected_records is not None and len(self.records) != self.expected_records:
            require(self.diagnostic, "manifest/order record count mismatch")
            self.problem("index", "manifest/order record count mismatch", file="order.jsonl",
                         expected=self.expected_records, verified=len(self.records))
        for relative, end in file_ends.items():
            try:
                actual = self.path(relative).stat().st_size
                require(actual == end, f"unindexed or missing payload bytes: {relative}")
            except READ_ERRORS as error:
                if not self.diagnostic:
                    raise
                self.problem("payload", error, file=relative, verified_bytes=end)
        if self.producer_ends is not None:
            try:
                require(sum(self.producer_ends.values()) == len(self.records) + self.write_failed,
                        "accepted/saved/write loss count mismatch")
                for row in self.records:
                    for cause in row["causes"]:
                        if cause.get("availability") == "not_saved":
                            require(reference(cause["event"]) not in self.by_event,
                                    "cause refers to a later saved record")
            except READ_ERRORS as error:
                if not self.diagnostic:
                    raise
                self.problem("index", error, file="order.jsonl")

    def read_record(self, index, file_ends, producer_sequences):
        require(set(index) == {"event", "write_seq", "offset", "length", "file"},
                "invalid order fields")
        event = reference(index["event"])
        require(event[0] == self.run and event not in self.by_event,
                "foreign or duplicate event identity")
        sequence = decimal(index["write_seq"], "write_seq")
        require(sequence == len(self.records) + 1, "noncontiguous writer sequence")
        preceding = producer_sequences.get(event[1], 0)
        gap = int(event[2]) - preceding - 1
        require(gap >= 0 and self.sequence_gaps + gap <= self.write_failed,
                "noncontiguous producer sequence without declared write loss")
        if self.producer_ends is not None:
            require(event[1] in self.producer_ends
                    and int(event[2]) <= self.producer_ends[event[1]],
                    "event exceeds accepted producer sequence")
        path = self.path(index["file"])
        require(re.fullmatch(r"(?:calls|events)-[0-9]{16}\.jsonl", path.name) is not None,
                "index does not name a Call/event shard")
        offset = decimal(index["offset"], "offset")
        length = decimal(index["length"], "length")
        require(length > 0, f"invalid payload length: file={index['file']}; length={length}")
        require(MAX_JSON is None or length <= MAX_JSON,
                f"payload length exceeds reader limit: file={index['file']}; length={length}; limit={MAX_JSON}")
        require(offset == file_ends.get(index["file"], 0),
                "payload offsets overlap or have a gap")
        require(MAX_INDEXED_BYTES is None or self.indexed_bytes + length <= MAX_INDEXED_BYTES,
                f"indexed payload byte limit exceeded: preceding={self.indexed_bytes}; next={length}; limit={MAX_INDEXED_BYTES}")
        _, payload = self.read_payload(index)
        route = str(PurePosixPath(index["file"]).parent)
        page_match = re.match(r"pages/p([0-9]+)/documents/d([0-9]+)(?:/|$)", route)
        request_match = re.fullmatch(r"network/requests/r([0-9]+)", route)
        row = {"index": index, "route": route, "page": None, "document": None,
               "request": None, "method": None, "operation": None, "causes": []}
        if page_match:
            row.update(page=page_match[1], document=page_match[2])
        if path.name.startswith("calls-"):
            require(set(payload) in ({"start_ns", "method", "arguments", "result"},
                                     {"start_ns", "method", "arguments", "exception"}),
                    "Call does not have the four-field contract")
            decimal(payload["start_ns"], "start_ns")
            require(isinstance(payload["method"], str) and isinstance(payload["arguments"], list),
                    "invalid Call method/arguments")
            row.update(kind="call", method=payload["method"], start_ns=payload["start_ns"],
                       cause_visibility="not_in_call_payload",
                       outcome="exception" if "exception" in payload else "result")
        else:
            require(type(payload.get("schema")) is int and payload["schema"] == 1,
                    "unsupported event schema")
            require(payload.get("event") == index["event"]
                    and payload.get("write_seq") == index["write_seq"]
                    and payload.get("route") == route, "event/index identity mismatch")
            require(isinstance(payload.get("kind"), str), "missing event kind")
            values = self.values(payload)
            row.update(kind=payload["kind"], operation=self.text(values, "operation"),
                       cause_visibility="recorded_in_event_payload")
            causes = payload.get("causes")
            require(isinstance(causes, list), "invalid causes")
            for cause in causes:
                key = reference(cause)
                if key not in self.by_event:
                    # 有明确写入丢失时保留缺失关系，不虚构被引用记录或写入序号。
                    require(self.write_failed > 0 and key[0] == self.run
                            and self.producer_ends is not None
                            and key[1] in self.producer_ends
                            and int(key[2]) <= self.producer_ends[key[1]]
                            and (key[1] != event[1] or int(key[2]) < int(event[2])),
                            "cause has no earlier indexed record")
                    row["causes"].append({"event": cause, "write_seq": None,
                                          "availability": "not_saved"})
                else:
                    row["causes"].append({"event": cause,
                                          "write_seq": self.by_event[key]["index"]["write_seq"]})
            document = self.text(values, "document_instance")
            if document is not None:
                decimal(document, "document_instance")
                require(row["document"] in (None, document), "document identity mismatch")
                row["document"] = document
                # 当前 Page 路由以文档实例作为页面身份。
                row["page"] = row["page"] or document
            if request_match:
                request = self.text(values, "request_instance")
                require(request == request_match[1], "request identity mismatch")
                row.update(request=request, url=self.text(values, "url"),
                           hop=self.text(values, "hop"))
        self.sequence_gaps += gap
        return row

    def path(self, relative):
        require(isinstance(relative, str) and bool(relative), "invalid relative path")
        require("\\" not in relative and ":" not in relative and "\x00" not in relative,
                "unsafe Trace path")
        parts = relative.split("/")
        require(all(part not in ("", ".", "..") for part in parts), "unsafe Trace path")
        target = self.root.joinpath(*parts).resolve(strict=True)
        require(target.is_relative_to(self.root) and target.is_file(), "Trace path escapes root")
        return target

    def read_json(self, relative):
        with self.path(relative).open("rb") as stream:
            data = stream.read(-1 if MAX_JSON is None else MAX_JSON + 1)
        require(MAX_JSON is None or len(data) <= MAX_JSON,
                f"JSON byte limit exceeded: file={relative}; bytes={len(data)}; limit={MAX_JSON}")
        return parse(data, relative)

    def read_payload(self, index):
        length = decimal(index["length"], "length")
        offset = decimal(index["offset"], "offset")
        path = self.path(index["file"])
        actual = path.stat().st_size
        require(0 < length and offset + length <= actual,
                f"indexed payload range exceeds file: file={index['file']}; offset={offset}; length={length}; file_bytes={actual}")
        with path.open("rb") as stream:
            stream.seek(offset)
            data = stream.read(length)
        require(len(data) == length and data.endswith(b"\n") and data.count(b"\n") == 1,
                "truncated or multiline indexed payload")
        raw = data.decode("utf-8", errors="strict")
        return raw, parse(raw, index["file"])

    @staticmethod
    def values(payload):
        items = payload.get("values")
        require(isinstance(items, list), "invalid event values")
        values = {}
        for item in items:
            require(isinstance(item, dict) and set(item) == {"name", "value"}
                    and isinstance(item["name"], str), "invalid event value entry")
            require(item["name"] not in values, "duplicate event value name")
            values[item["name"]] = item["value"]
        return values

    @staticmethod
    def text(values, key):
        value = values.get(key)
        if value is None:
            return None
        require(isinstance(value, dict) and value.get("type") == "string"
                and isinstance(value.get("units"), str), f"invalid text value: {key}")
        require(decimal(value.get("length"), key + " length") ==
                len(value["units"].encode("utf-16-le", errors="surrogatepass")) // 2,
                f"UTF16 length mismatch: {key}")
        return value["units"]

    def summary(self):
        calls = [row for row in self.records if row["kind"] == "call"]
        result = {"run": self.run, "complete": self.complete, "records": len(self.records),
                "finished": self.finished, "dropped": self.dropped,
                "write_failed": self.write_failed,
                "calls": len(calls), "events": len(self.records) - len(calls),
                "indexed_bytes": self.indexed_bytes,
                "pages": sorted({r["page"] for r in self.records if r["page"]}, key=int),
                "requests": sorted({r["request"] for r in self.records if r["request"]}, key=int),
                "methods": dict(sorted(Counter(r["method"] for r in calls).items())),
                "cause_semantics": RELATION, "ordering": "writer order, not entry start_ns order",
                "validation": "manifest and indexed payloads; body/blob bytes checked when selected",
                "limits": {"json_bytes": MAX_JSON, "records": MAX_RECORDS,
                           "indexed_bytes": MAX_INDEXED_BYTES, "selected_body_bytes": MAX_BODY}}
        if self.diagnostic:
            result["diagnostic"] = self.diagnostic_status()
        return result

    def select(self, page=None, request=None, method=None):
        return [r for r in self.records if (page is None or r["page"] == page)
                and (request is None or r["request"] == request)
                and (method is None or r["method"] == method)]

    def blob(self, relative):
        path = self.path(relative)
        require(path.suffix == ".bin", "blob must name a .bin file")
        size = path.stat().st_size
        require(MAX_BODY is None or size <= MAX_BODY,
                f"blob byte limit exceeded: file={relative}; bytes={size}; limit={MAX_BODY}")
        with path.open("rb") as stream:
            data = stream.read(-1 if MAX_BODY is None else MAX_BODY + 1)
        require(MAX_BODY is None or len(data) <= MAX_BODY,
                f"blob byte limit exceeded: file={relative}; bytes={len(data)}; limit={MAX_BODY}")
        return data

    def body(self, request, hop, direction):
        operation = direction + "_body"
        chunks = []
        length = 0
        end = None
        observed = []
        stopped_at = None
        for row in self.select(request=request):
            if row.get("hop") != hop or row["operation"] not in (operation, operation + "_end"):
                continue
            source = row["index"]["file"]
            try:
                require(end is None, "duplicate End or chunk after End")
                _, payload = self.read_payload(row["index"])
                values = self.values(payload)
                if row["operation"] == operation:
                    require(decimal(self.text(values, "offset"), "body offset") == length,
                            "body offset gap or overlap (not a contiguous prefix)")
                    value = values.get("bytes")
                    require(isinstance(value, dict) and value.get("type") == "bytes", "missing body bytes")
                    identity = row["index"]["event"]
                    expected_blob = (row["route"] + "/blobs/p" + identity["producer"]
                                     + "-s" + identity["seq"] + "-v0.bin")
                    require(value.get("blob") == expected_blob, "body blob belongs to another record")
                    source = expected_blob
                    data = self.blob(expected_blob)
                    require(0 < len(data) <= 16384 and len(data) == decimal(value.get("length"), "blob length"),
                            "body blob length mismatch")
                    require(MAX_BODY is None or length + len(data) <= MAX_BODY,
                            f"body byte limit exceeded: request={request}; hop={hop}; preceding={length}; chunk={len(data)}; limit={MAX_BODY}")
                    chunks.append(data)
                    length += len(data)
                else:
                    require(decimal(self.text(values, "length"), "body end length") == length,
                            "body End length mismatch")
                    present = values.get("present")
                    require(isinstance(present, dict) and present.get("type") == "boolean"
                            and type(present.get("value")) is bool, "invalid body present flag")
                    require(present["value"] or length == 0, "absent body has bytes")
                    end = present["value"]
                observed.append(row["index"]["write_seq"])
            except READ_ERRORS as error:
                if not self.diagnostic:
                    raise
                stopped_at = self.problem("body", error, file=source,
                                          write_seq=row["index"]["write_seq"])
                break
        require(bool(observed) or stopped_at is not None,
                "no body observation for selected request/hop/direction")
        data = b"".join(chunks)
        info = {"request": request, "hop": hop, "direction": direction,
                "status": ("entity_end_observed" if end is not None and stopped_at is None
                           else "observed_prefix" if observed else "unavailable"),
                "present": end, "bytes": length, "sha256": hashlib.sha256(data).hexdigest(),
                "write_sequences": observed,
                "meaning": ("cached entity bytes; not a new network transfer; End does not prove JS consumption"
                            if direction == "cache" else
                            "backend entity bytes; End does not prove decoding, JS consumption or peer receipt")}
        if stopped_at is not None:
            info["stopped_at"] = stopped_at
        return info, data

    def export(self, destination, data):
        path = Path(destination).resolve()
        require(not path.is_relative_to(self.root), "output must be outside the Trace input tree")
        with path.open("xb") as stream:
            stream.write(data)


def nonnegative(value):
    try:
        number = int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("expected integer") from error
    if number < 0:
        raise argparse.ArgumentTypeError("expected nonnegative integer")
    return number


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", help="static Trace directory containing session.json")
    parser.add_argument("--diagnostic", action="store_true",
                        help="read the validated prefix of a failed/incomplete Trace; report every stop")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("summary", help="validate indexes and summarize recorded coverage")
    records = commands.add_parser("records", help="filter in writer order; payloads use show")
    records.add_argument("--page")
    records.add_argument("--request")
    records.add_argument("--method")
    records.add_argument("--offset", type=nonnegative, default=0)
    records.add_argument("--limit", type=nonnegative, default=50)
    show = commands.add_parser("show", help="show index, recorded causes and unchanged payload JSON")
    show.add_argument("write_seq", type=nonnegative)
    body = commands.add_parser("body", help="inspect or export one network body")
    body.add_argument("--request", required=True)
    body.add_argument("--hop", default="0")
    body.add_argument("--direction", choices=["request", "response", "cache"], required=True)
    body.add_argument("--output")
    blob = commands.add_parser("blob", help="inspect or export an explicitly selected binary file")
    blob.add_argument("path")
    blob.add_argument("--output")
    args = parser.parse_args(argv)
    try:
        trace = Trace(args.root, diagnostic=args.diagnostic)
        if args.command == "summary":
            emit(trace.summary())
        elif args.command == "records":
            selected = trace.select(args.page, args.request, args.method)
            result = selected[args.offset:args.offset + args.limit]
            response = {"matched": len(selected), "returned": len(result), "offset": args.offset,
                        "cause_semantics": RELATION, "records": result}
            if args.diagnostic:
                response["diagnostic"] = trace.diagnostic_status()
            emit(response)
        elif args.command == "show":
            require(0 < args.write_seq <= len(trace.records), "writer sequence not found")
            row = trace.records[args.write_seq - 1]
            raw, _ = trace.read_payload(row["index"])
            # 嵌入原 JSON 文本，保留数字写法和作者数据的原始类型标签。
            if hasattr(sys.stdout, "reconfigure"):
                sys.stdout.reconfigure(encoding="utf-8", errors="strict")
            context = (',"diagnostic":' + json.dumps(trace.diagnostic_status(), ensure_ascii=True)
                       if args.diagnostic else "")
            print('{"record":' + json.dumps(row, ensure_ascii=True)
                  + context + ',"payload":' + raw.rstrip("\n") + '}')
        else:
            if args.command == "body":
                info, data = trace.body(args.request, args.hop, args.direction)
            else:
                data = trace.blob(args.path)
                info = {"blob": args.path, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
            info["preview_hex"] = data[:64].hex()
            info["preview_bytes"] = min(len(data), 64)
            if args.output:
                require(info.get("status") != "unavailable",
                        "selected body has no validated observations to export")
                trace.export(args.output, data)
                info["exported_to"] = str(Path(args.output).resolve())
            if args.diagnostic:
                info["diagnostic"] = trace.diagnostic_status()
            emit(info)
        return 0
    except READ_ERRORS as error:
        print("trace-view: " + ascii(str(error)), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
