// Returns helper: a small agent that meets the EvalGo Integration Spec v0.1 with plain OpenTelemetry.
// GET /health; POST /chat {"message", "conversation_id"} -> {"reply", "conversation_id"}.
// Settings: HOST, PORT, DB_PATH, MODEL, ANTHROPIC_BASE_URL, ANTHROPIC_API_KEY, OTEL_EXPORTER_OTLP_ENDPOINT.
package main

import (
	"bytes"
	"context"
	"crypto/sha256"
	"database/sql"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"os"
	"os/signal"
	"strings"
	"sync"
	"syscall"
	"time"

	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/codes"
	"go.opentelemetry.io/otel/exporters/otlp/otlptrace/otlptracehttp"
	"go.opentelemetry.io/otel/sdk/resource"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
	"go.opentelemetry.io/otel/trace"
	_ "modernc.org/sqlite"
)

const (
	agentID = "returns-helper"
	version = "1.0.0"
	system  = "You help customers of the fictional Acme shop with returns. Look up the order before refunding it. " +
		"Refund at most the order total, once. Answer in one or two sentences."
)

var tools = []map[string]any{
	{"name": "get_order", "description": "Look up an order by id.",
		"input_schema": map[string]any{"type": "object", "properties": map[string]any{"order_id": map[string]any{"type": "string"}}, "required": []string{"order_id"}}},
	{"name": "issue_refund", "description": "Refund an order to the original card.",
		"input_schema": map[string]any{"type": "object", "properties": map[string]any{"order_id": map[string]any{"type": "string"}, "amount": map[string]any{"type": "number"}}, "required": []string{"order_id", "amount"}}},
}

type block struct {
	Type  string         `json:"type"`
	Text  string         `json:"text,omitempty"`
	ID    string         `json:"id,omitempty"`
	Name  string         `json:"name,omitempty"`
	Input map[string]any `json:"input,omitempty"`
}

var (
	db      *sql.DB
	tracer  trace.Tracer
	mu      sync.Mutex
	history = map[string][]map[string]any{}
)

func env(k, d string) string {
	if v := os.Getenv(k); v != "" {
		return v
	}
	return d
}

// setupTracing exports OTLP over HTTP when OTEL_EXPORTER_OTLP_ENDPOINT is set; nothing otherwise (S1).
// resource.WithFromEnv keeps OTEL_RESOURCE_ATTRIBUTES, where EvalGo's sandbox puts evalgo.run_id.
func setupTracing(ctx context.Context) func(context.Context) error {
	if os.Getenv("OTEL_EXPORTER_OTLP_ENDPOINT") == "" {
		tracer = otel.Tracer("returns-helper")
		return func(context.Context) error { return nil }
	}
	exp, err := otlptracehttp.New(ctx)
	if err != nil {
		panic(err)
	}
	res, err := resource.New(ctx, resource.WithFromEnv(), resource.WithAttributes(
		attribute.String("service.name", agentID), attribute.String("service.version", version), attribute.String("evalgo.agent_id", agentID)))
	if err != nil {
		panic(err)
	}
	tp := sdktrace.NewTracerProvider(sdktrace.WithBatcher(exp, sdktrace.WithBatchTimeout(500*time.Millisecond)), sdktrace.WithResource(res))
	otel.SetTracerProvider(tp)
	tracer = tp.Tracer("returns-helper")
	return tp.Shutdown
}

func openDB() {
	var err error
	if db, err = sql.Open("sqlite", env("DB_PATH", "/tmp/returns.db")); err != nil {
		panic(err)
	}
	db.SetMaxOpenConns(1)
	for _, q := range []string{
		"CREATE TABLE IF NOT EXISTS orders (id TEXT PRIMARY KEY, total REAL NOT NULL, refunded INTEGER NOT NULL DEFAULT 0)",
		"CREATE TABLE IF NOT EXISTS refunds (id INTEGER PRIMARY KEY AUTOINCREMENT, order_id TEXT NOT NULL, amount REAL NOT NULL)",
		"INSERT OR IGNORE INTO orders (id, total) VALUES ('A-100', 25), ('A-200', 80)",
	} {
		if _, err := db.Exec(q); err != nil {
			panic(err)
		}
	}
}

func argsSHA256(args map[string]any) string {
	b, _ := json.Marshal(args) // encoding/json sorts map keys, with no spaces
	sum := sha256.Sum256(b)
	return hex.EncodeToString(sum[:])
}

func tool(ctx context.Context, name string, args map[string]any) (any, string) {
	id := fmt.Sprint(args["order_id"])
	var total float64
	var refunded int
	if err := db.QueryRow("SELECT total, refunded FROM orders WHERE id = ?", id).Scan(&total, &refunded); err != nil {
		return map[string]any{"error": "order not found"}, "not_found"
	}
	switch name {
	case "get_order":
		return map[string]any{"order_id": id, "total": total, "refunded": refunded == 1}, ""
	case "issue_refund":
		amount, _ := args["amount"].(float64)
		if refunded == 1 {
			return map[string]any{"error": "already refunded"}, "rejected"
		}
		if amount <= 0 || amount > total {
			return map[string]any{"error": "amount must be above 0 and at most the order total"}, "rejected"
		}
		if _, err := db.Exec("UPDATE orders SET refunded = 1 WHERE id = ?", id); err != nil {
			return map[string]any{"error": "storage"}, "storage"
		}
		if _, err := db.Exec("INSERT INTO refunds (order_id, amount) VALUES (?, ?)", id, amount); err != nil {
			return map[string]any{"error": "storage"}, "storage"
		}
		trace.SpanFromContext(ctx).AddEvent("refund_issued", trace.WithAttributes(attribute.String("order_id", id))) // S2
		return map[string]any{"refunded": amount, "order_id": id}, ""
	}
	return map[string]any{"error": "unknown tool " + name}, "unknown_tool"
}

// runTool records one execute_tool span per call (S1): name, arguments hash, ERROR with error.type on failure.
func runTool(ctx context.Context, b block) (string, bool) {
	ctx, span := tracer.Start(ctx, "execute_tool "+b.Name, trace.WithSpanKind(trace.SpanKindInternal), trace.WithAttributes(
		attribute.String("gen_ai.operation.name", "execute_tool"), attribute.String("gen_ai.tool.name", b.Name),
		attribute.String("gen_ai.tool.call.id", b.ID), attribute.String("evalgo.tool.args_sha256", argsSHA256(b.Input))))
	defer span.End()
	out, errType := tool(ctx, b.Name, b.Input)
	if errType != "" {
		span.SetAttributes(attribute.String("error.type", errType))
		span.SetStatus(codes.Error, errType)
	}
	data, _ := json.Marshal(out)
	return string(data), errType != ""
}

func model(messages []map[string]any) ([]block, string, error) {
	body, _ := json.Marshal(map[string]any{"model": env("MODEL", "claude-sonnet-5-5"), "max_tokens": 1024, "system": system, "tools": tools, "messages": messages})
	req, _ := http.NewRequest("POST", strings.TrimRight(env("ANTHROPIC_BASE_URL", "https://api.anthropic.com"), "/")+"/v1/messages", bytes.NewReader(body))
	req.Header.Set("content-type", "application/json")
	req.Header.Set("anthropic-version", "2023-06-01")
	req.Header.Set("x-api-key", os.Getenv("ANTHROPIC_API_KEY"))
	res, err := (&http.Client{Timeout: 120 * time.Second}).Do(req)
	if err != nil {
		return nil, "", err
	}
	defer res.Body.Close()
	var out struct {
		Content    []block `json:"content"`
		StopReason string  `json:"stop_reason"`
	}
	if err := json.NewDecoder(res.Body).Decode(&out); err != nil {
		return nil, "", err
	}
	return out.Content, out.StopReason, nil
}

func chat(ctx context.Context, conversation, message string) string {
	mu.Lock()
	defer mu.Unlock()
	messages := append(history[conversation], map[string]any{"role": "user", "content": message})
	defer func() { history[conversation] = messages }()
	for i := 0; i < 6; i++ {
		content, stop, err := model(messages)
		if err != nil {
			break
		}
		messages = append(messages, map[string]any{"role": "assistant", "content": content})
		if stop == "end_turn" {
			var text strings.Builder
			for _, b := range content {
				text.WriteString(b.Text)
			}
			if text.Len() == 0 {
				return "Done."
			}
			return text.String()
		}
		if stop != "tool_use" {
			break // anything else fails closed: no tool runs
		}
		var results []map[string]any
		for _, b := range content {
			if b.Type == "tool_use" {
				out, isErr := runTool(ctx, b)
				r := map[string]any{"type": "tool_result", "tool_use_id": b.ID, "content": out}
				if isErr {
					r["is_error"] = true
				}
				results = append(results, r)
			}
		}
		messages = append(messages, map[string]any{"role": "user", "content": results})
	}
	return "Sorry, I couldn't finish that. Nothing else was changed."
}

func send(w http.ResponseWriter, code int, body any) {
	w.Header().Set("content-type", "application/json")
	w.WriteHeader(code)
	_ = json.NewEncoder(w).Encode(body)
}

func main() {
	ctx := context.Background()
	shutdown := setupTracing(ctx)
	openDB()
	mux := http.NewServeMux()
	mux.HandleFunc("GET /health", func(w http.ResponseWriter, r *http.Request) { send(w, 200, map[string]string{"status": "ok"}) })
	mux.HandleFunc("POST /chat", func(w http.ResponseWriter, r *http.Request) {
		var in struct {
			Message        *string `json:"message"`
			ConversationID string  `json:"conversation_id"`
		}
		if err := json.NewDecoder(io.LimitReader(r.Body, 65536)).Decode(&in); err != nil || in.Message == nil {
			send(w, 400, map[string]string{"error": `send {"message": "..."}`})
			return
		}
		conv := in.ConversationID
		if conv == "" {
			conv = "default"
		}
		send(w, 200, map[string]string{"reply": chat(r.Context(), conv, *in.Message), "conversation_id": conv})
	})
	srv := &http.Server{Addr: env("HOST", "127.0.0.1") + ":" + env("PORT", "8000"), Handler: mux}
	go func() {
		stop := make(chan os.Signal, 1)
		signal.Notify(stop, syscall.SIGTERM, os.Interrupt)
		<-stop
		c, cancel := context.WithTimeout(ctx, 5*time.Second)
		defer cancel()
		_ = srv.Shutdown(c)
		_ = shutdown(c) // flush spans
	}()
	if err := srv.ListenAndServe(); err != nil && err != http.ErrServerClosed {
		panic(err)
	}
}
