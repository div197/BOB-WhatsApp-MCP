package main

import (
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"net/http"
	"sort"
	"strconv"
	"strings"
	"time"
	"unicode"

	"go.mau.fi/whatsmeow"
)

func writeReadJSON(w http.ResponseWriter, statusCode int, payload interface{}) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(statusCode)
	_ = json.NewEncoder(w).Encode(payload)
}

func hasSearchableTokenRune(value string) bool {
	for _, r := range value {
		if unicode.IsLetter(r) || unicode.IsDigit(r) {
			return true
		}
	}
	return false
}

func parseReadIntParam(r *http.Request, name string, fallback, minVal, maxVal int) int {
	raw := strings.TrimSpace(r.URL.Query().Get(name))
	if raw == "" {
		return fallback
	}
	parsed, err := strconv.Atoi(raw)
	if err != nil {
		return fallback
	}
	if parsed < minVal {
		return minVal
	}
	if parsed > maxVal {
		return maxVal
	}
	return parsed
}

func parseReadBoolParam(r *http.Request, name string, fallback bool) bool {
	raw := strings.TrimSpace(strings.ToLower(r.URL.Query().Get(name)))
	switch raw {
	case "1", "true", "yes", "on":
		return true
	case "0", "false", "no", "off":
		return false
	default:
		return fallback
	}
}

func formatDBTimestamp(value interface{}) string {
	switch v := value.(type) {
	case nil:
		return ""
	case time.Time:
		if v.IsZero() {
			return ""
		}
		return v.UTC().Format(time.RFC3339Nano)
	case []byte:
		return formatTimestampString(string(v))
	case string:
		return formatTimestampString(v)
	default:
		return formatTimestampString(fmt.Sprint(v))
	}
}

func formatTimestampString(raw string) string {
	trimmed := strings.TrimSpace(raw)
	if trimmed == "" {
		return ""
	}
	for _, layout := range []string{
		time.RFC3339Nano,
		time.RFC3339,
		"2006-01-02 15:04:05.999999999 -0700 MST",
		"2006-01-02 15:04:05 -0700 MST",
		"2006-01-02 15:04:05.999999999Z07:00",
		"2006-01-02 15:04:05Z07:00",
		"2006-01-02 15:04:05.999999999-07:00",
		"2006-01-02 15:04:05-07:00",
		"2006-01-02 15:04:05.999999999",
		"2006-01-02 15:04:05",
		"2006-01-02T15:04:05",
	} {
		if parsed, err := time.Parse(layout, trimmed); err == nil {
			return parsed.UTC().Format(time.RFC3339Nano)
		}
	}
	return trimmed
}

func decodeStructuredJSON(raw string) map[string]interface{} {
	trimmed := strings.TrimSpace(raw)
	if trimmed == "" || trimmed == "{}" {
		return map[string]interface{}{}
	}
	var decoded map[string]interface{}
	if err := json.Unmarshal([]byte(trimmed), &decoded); err == nil && decoded != nil {
		return decoded
	}
	return map[string]interface{}{}
}

func scanChatRecord(rows *sql.Rows) (map[string]interface{}, error) {
	var (
		jid          string
		name         sql.NullString
		lastTime     interface{}
		lastMessage  sql.NullString
		lastSender   sql.NullString
		lastIsFromMe sql.NullBool
	)
	if err := rows.Scan(&jid, &name, &lastTime, &lastMessage, &lastSender, &lastIsFromMe); err != nil {
		return nil, err
	}
	var nameVal interface{}
	if name.Valid {
		nameVal = name.String
	}
	var lastTimeVal interface{}
	if formatted := formatDBTimestamp(lastTime); formatted != "" {
		lastTimeVal = formatted
	}
	var lastMsgVal interface{}
	if lastMessage.Valid {
		lastMsgVal = lastMessage.String
	}
	var lastSenderVal interface{}
	if lastSender.Valid {
		lastSenderVal = lastSender.String
	}
	var lastFromMeVal interface{}
	if lastIsFromMe.Valid {
		lastFromMeVal = lastIsFromMe.Bool
	}
	return map[string]interface{}{
		"jid":               jid,
		"name":              nameVal,
		"last_message_time": lastTimeVal,
		"last_message":      lastMsgVal,
		"last_sender":       lastSenderVal,
		"last_is_from_me":   lastFromMeVal,
	}, nil
}

type bridgeReadMessage struct {
	payload   map[string]interface{}
	chatJID   string
	id        string
	timestamp string
	sortOrder float64
}

func timestampOrderFloat(iso string) float64 {
	if parsed, err := time.Parse(time.RFC3339Nano, iso); err == nil {
		return float64(parsed.UnixNano()) / 1e9
	}
	if parsed, err := time.Parse(time.RFC3339, iso); err == nil {
		return float64(parsed.Unix())
	}
	return 0
}

func scanMessageRecord(rows *sql.Rows) (bridgeReadMessage, error) {
	var (
		tsRaw           interface{}
		sender          sql.NullString
		chatName        sql.NullString
		content         sql.NullString
		isFromMe        bool
		chatJID         string
		id              string
		mediaType       sql.NullString
		messageKind     sql.NullString
		structuredRaw   sql.NullString
		quotedMsgID     sql.NullString
		quotedSenderJID sql.NullString
		isForwarded     bool
		forwardingScore int
	)
	if err := rows.Scan(
		&tsRaw,
		&sender,
		&chatName,
		&content,
		&isFromMe,
		&chatJID,
		&id,
		&mediaType,
		&messageKind,
		&structuredRaw,
		&quotedMsgID,
		&quotedSenderJID,
		&isForwarded,
		&forwardingScore,
	); err != nil {
		return bridgeReadMessage{}, err
	}
	tsISO := formatDBTimestamp(tsRaw)
	var chatNameVal, mediaVal, kindVal, quotedIDVal, quotedSenderVal interface{}
	if chatName.Valid {
		chatNameVal = chatName.String
	}
	if mediaType.Valid && mediaType.String != "" {
		mediaVal = mediaType.String
	}
	if messageKind.Valid && messageKind.String != "" {
		kindVal = messageKind.String
	}
	if quotedMsgID.Valid && quotedMsgID.String != "" {
		quotedIDVal = quotedMsgID.String
	}
	if quotedSenderJID.Valid && quotedSenderJID.String != "" {
		quotedSenderVal = quotedSenderJID.String
	}
	record := map[string]interface{}{
		"timestamp":         tsISO,
		"sender":            sender.String,
		"sender_name":       nil,
		"chat_name":         chatNameVal,
		"content":           content.String,
		"is_from_me":        isFromMe,
		"chat_jid":          chatJID,
		"id":                id,
		"media_type":        mediaVal,
		"message_kind":      kindVal,
		"structured_data":   decodeStructuredJSON(structuredRaw.String),
		"quoted_message_id": quotedIDVal,
		"quoted_sender_jid": quotedSenderVal,
		"is_forwarded":      isForwarded,
		"forwarding_score":  forwardingScore,
	}
	return bridgeReadMessage{
		payload:   record,
		chatJID:   chatJID,
		id:        id,
		timestamp: tsISO,
		sortOrder: timestampOrderFloat(tsISO),
	}, nil
}

const messageTimestampJulianExpr = `COALESCE(julianday(messages.timestamp), julianday(substr(messages.timestamp, 1, 19)))`

func sqlTimestampJulianExpr(column string) string {
	return fmt.Sprintf("COALESCE(julianday(%[1]s), julianday(substr(%[1]s, 1, 19)))", column)
}

func canonicalJIDValue(identifier string) string {
	raw := strings.TrimSpace(identifier)
	atIdx := strings.IndexByte(raw, '@')
	if atIdx < 0 {
		if colonIdx := strings.IndexByte(raw, ':'); colonIdx >= 0 {
			return raw[:colonIdx]
		}
		return raw
	}
	user := raw[:atIdx]
	domain := raw[atIdx+1:]
	if colonIdx := strings.IndexByte(user, ':'); colonIdx >= 0 {
		user = user[:colonIdx]
	}
	if domain == "" {
		return user
	}
	return user + "@" + domain
}

var sqlLikeEscaper = strings.NewReplacer(`\`, `\\`, `%`, `\%`, `_`, `\_`)

func normalizeDirectLookupBare(identifier string) string {
	trimmed := strings.TrimSpace(identifier)
	if trimmed == "" {
		return ""
	}
	if strings.Contains(trimmed, "@") {
		user := strings.SplitN(trimmed, "@", 2)[0]
		return strings.SplitN(user, ":", 2)[0]
	}
	if normalized, err := normalizePairingPhone(trimmed); err == nil {
		return normalized
	}
	return strings.SplitN(trimmed, ":", 2)[0]
}

func buildSenderMatchSQL(column, identifier string) (string, []interface{}) {
	raw := strings.TrimSpace(identifier)
	if raw == "" {
		return column + " = ?", []interface{}{""}
	}
	user, domain, hasAt := strings.Cut(raw, "@")
	bare := strings.SplitN(user, ":", 2)[0]
	if bare == "" {
		return column + " = ?", []interface{}{raw}
	}
	escBare := sqlLikeEscaper.Replace(bare)
	if hasAt && domain != "" {
		canonical := bare + "@" + domain
		escDomain := sqlLikeEscaper.Replace(domain)
		clause := fmt.Sprintf("(%[1]s IN (?, ?, ?) OR (%[1]s LIKE ? ESCAPE '\\' AND (%[1]s LIKE ? ESCAPE '\\' OR %[1]s NOT LIKE '%%@%%')))", column)
		return clause, []interface{}{raw, canonical, bare, escBare + ":%", escBare + ":%@" + escDomain}
	}
	clause := fmt.Sprintf("(%[1]s IN (?, ?) OR %[1]s LIKE ? ESCAPE '\\' OR %[1]s LIKE ? ESCAPE '\\')", column)
	return clause, []interface{}{raw, bare, escBare + ":%", escBare + "@%"}
}

const readMessageSelectCols = `messages.timestamp, messages.sender, chats.name, messages.content, messages.is_from_me,
	chats.jid, messages.id, messages.media_type, COALESCE(messages.message_kind, ''),
	COALESCE(messages.structured_data, '{}'), COALESCE(messages.quoted_message_id, ''),
	COALESCE(messages.quoted_sender_jid, ''), COALESCE(messages.is_forwarded, 0),
	COALESCE(messages.forwarding_score, 0)`

func fetchMessageContextFromDB(db *sql.DB, messageID, chatJID string, before, after int) (bridgeReadMessage, []bridgeReadMessage, []bridgeReadMessage, int, error) {
	filters := "messages.id = ?"
	params := []interface{}{messageID}
	if strings.TrimSpace(chatJID) != "" {
		filters += " AND messages.chat_jid = ?"
		params = append(params, chatJID)
	}
	targetRows, err := db.Query(
		`SELECT `+readMessageSelectCols+` FROM messages JOIN chats ON messages.chat_jid = chats.jid WHERE `+filters+` ORDER BY messages.chat_jid LIMIT 2`,
		params...,
	)
	if err != nil {
		return bridgeReadMessage{}, nil, nil, http.StatusInternalServerError, err
	}
	var targets []bridgeReadMessage
	for targetRows.Next() {
		item, scanErr := scanMessageRecord(targetRows)
		if scanErr != nil {
			targetRows.Close()
			return bridgeReadMessage{}, nil, nil, http.StatusInternalServerError, scanErr
		}
		targets = append(targets, item)
	}
	if err := targetRows.Close(); err != nil {
		return bridgeReadMessage{}, nil, nil, http.StatusInternalServerError, err
	}
	if len(targets) == 0 {
		return bridgeReadMessage{}, nil, nil, http.StatusNotFound, fmt.Errorf("Message with ID %s not found", messageID)
	}
	if len(targets) > 1 {
		return bridgeReadMessage{}, nil, nil, http.StatusConflict, fmt.Errorf("Message ID %s exists in multiple chats; provide chat_jid", messageID)
	}
	target := targets[0]

	beforeRows, err := db.Query(
		`SELECT `+readMessageSelectCols+` FROM messages JOIN chats ON messages.chat_jid = chats.jid
		 WHERE messages.chat_jid = ? AND messages.id <> ? AND (
			`+messageTimestampJulianExpr+` < julianday(?) OR
			(`+messageTimestampJulianExpr+` = julianday(?) AND messages.id < ?)
		 )
		 ORDER BY `+messageTimestampJulianExpr+` DESC, messages.id DESC LIMIT ?`,
		target.chatJID, target.id, target.timestamp, target.timestamp, target.id, before,
	)
	if err != nil {
		return bridgeReadMessage{}, nil, nil, http.StatusInternalServerError, err
	}
	var beforeList []bridgeReadMessage
	for beforeRows.Next() {
		item, scanErr := scanMessageRecord(beforeRows)
		if scanErr == nil {
			beforeList = append(beforeList, item)
		}
	}
	_ = beforeRows.Close()
	for i, j := 0, len(beforeList)-1; i < j; i, j = i+1, j-1 {
		beforeList[i], beforeList[j] = beforeList[j], beforeList[i]
	}

	afterRows, err := db.Query(
		`SELECT `+readMessageSelectCols+` FROM messages JOIN chats ON messages.chat_jid = chats.jid
		 WHERE messages.chat_jid = ? AND messages.id <> ? AND (
			`+messageTimestampJulianExpr+` > julianday(?) OR
			(`+messageTimestampJulianExpr+` = julianday(?) AND messages.id > ?)
		 )
		 ORDER BY `+messageTimestampJulianExpr+` ASC, messages.id ASC LIMIT ?`,
		target.chatJID, target.id, target.timestamp, target.timestamp, target.id, after,
	)
	if err != nil {
		return bridgeReadMessage{}, nil, nil, http.StatusInternalServerError, err
	}
	var afterList []bridgeReadMessage
	for afterRows.Next() {
		item, scanErr := scanMessageRecord(afterRows)
		if scanErr == nil {
			afterList = append(afterList, item)
		}
	}
	_ = afterRows.Close()

	return target, beforeList, afterList, http.StatusOK, nil
}

func resolveSenderDisplayNames(db *sql.DB, records []map[string]interface{}) {
	if db == nil || len(records) == 0 {
		return
	}
	cache := make(map[string]string)
	lookup := func(sender string) string {
		trimmed := strings.TrimSpace(sender)
		if trimmed == "" {
			return ""
		}
		if cached, ok := cache[trimmed]; ok {
			return cached
		}
		bare := strings.SplitN(trimmed, "@", 2)[0]
		if colon := strings.IndexByte(bare, ':'); colon > 0 {
			bare = bare[:colon]
		}
		var found sql.NullString
		_ = db.QueryRow(
			`SELECT label FROM (
				SELECT COALESCE(NULLIF(display_label, ''), '') AS label, 0 AS prio
				FROM contact_identities
				WHERE (canonical_jid IN (?, ?, ?) OR alias_jid IN (?, ?, ?))
				  AND COALESCE(display_label, '') <> ''
				UNION ALL
				SELECT COALESCE(NULLIF(name, ''), '') AS label, 1 AS prio
				FROM chats
				WHERE jid IN (?, ?, ?)
				  AND COALESCE(name, '') <> ''
			)
			ORDER BY prio ASC
			LIMIT 1`,
			trimmed, bare+"@s.whatsapp.net", bare+"@lid",
			trimmed, bare+"@s.whatsapp.net", bare+"@lid",
			trimmed, bare+"@s.whatsapp.net", bare+"@lid",
		).Scan(&found)
		cache[trimmed] = strings.TrimSpace(found.String)
		return cache[trimmed]
	}
	for _, record := range records {
		if record == nil {
			continue
		}
		sender, _ := record["sender"].(string)
		if resolved := lookup(sender); resolved != "" {
			record["sender_name"] = resolved
		}
	}
}

// sanitizeFTS5Query turns punctuation-heavy searches into quoted literal FTS5 tokens
// so user queries containing '-', ':', '+', or unmatched quotes do not trigger syntax errors.
func sanitizeFTS5Query(raw string) string {
	tokens := make([]string, 0, 8)
	var current strings.Builder
	flush := func() {
		if current.Len() > 0 {
			tokens = append(tokens, `"`+current.String()+`"`)
			current.Reset()
		}
	}
	for _, r := range raw {
		if unicode.IsLetter(r) || unicode.IsDigit(r) {
			current.WriteRune(r)
		} else {
			flush()
		}
	}
	flush()
	return strings.Join(tokens, " ")
}

func isFTSQuerySyntaxError(err error) bool {
	if err == nil {
		return false
	}
	lower := strings.ToLower(err.Error())
	return strings.Contains(lower, "fts") || strings.Contains(lower, "syntax error") || strings.Contains(lower, "no such column") || strings.Contains(lower, "unterminated")
}

func queryFTSSearchRows(db *sql.DB, query, chatJID string, limit int) (*sql.Rows, error) {
	orderExpr := sqlTimestampJulianExpr("timestamp") + " DESC, rowid DESC"
	if chatJID != "" {
		escChat := "%" + sqlLikeEscaper.Replace(chatJID) + "%"
		return db.Query(
			`SELECT id, chat_jid, COALESCE(sender, ''), COALESCE(content, ''), timestamp FROM messages_fts WHERE messages_fts MATCH ? AND chat_jid LIKE ? ESCAPE '\' ORDER BY `+orderExpr+` LIMIT ?`,
			query, escChat, limit,
		)
	}
	return db.Query(
		`SELECT id, chat_jid, COALESCE(sender, ''), COALESCE(content, ''), timestamp FROM messages_fts WHERE messages_fts MATCH ? ORDER BY `+orderExpr+` LIMIT ?`,
		query, limit,
	)
}

func registerReadRoutes(mux *http.ServeMux, _ *whatsmeow.Client, messageStore *MessageStore) {
	if mux == nil || messageStore == nil || messageStore.db == nil {
		return
	}

	mux.HandleFunc("/api/reads/health", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodGet {
			http.Error(w, "Method not allowed", http.StatusMethodNotAllowed)
			return
		}
		var chatCount, msgCount, identityCount int
		_ = messageStore.db.QueryRow(`SELECT COUNT(*) FROM chats`).Scan(&chatCount)
		_ = messageStore.db.QueryRow(`SELECT COUNT(*) FROM messages`).Scan(&msgCount)
		_ = messageStore.db.QueryRow(`SELECT COUNT(*) FROM contact_identities`).Scan(&identityCount)
		writeReadJSON(w, http.StatusOK, map[string]interface{}{
			"success":                true,
			"message_schema_version": messageSchemaVersion,
			"fts5_enabled":           sqliteHasFTS5(messageStore.db),
			"chat_count":             chatCount,
			"message_count":          msgCount,
			"contact_identity_count": identityCount,
			"operations":             messageStore.operationalSummary(),
			"protocol":               whatsmeowProtocolHealth(messageStore),
		})
	})

	mux.HandleFunc("/api/reads/chats", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodGet {
			http.Error(w, "Method not allowed", http.StatusMethodNotAllowed)
			return
		}
		query := strings.TrimSpace(r.URL.Query().Get("query"))
		limit := parseReadIntParam(r, "limit", 20, 1, 200)
		page := parseReadIntParam(r, "page", 0, 0, 100000)
		includeLast := parseReadBoolParam(r, "include_last_message", true)
		sortBy := strings.TrimSpace(r.URL.Query().Get("sort_by"))
		if sortBy == "" {
			sortBy = "last_active"
		}
		if sortBy != "last_active" && sortBy != "name" {
			writeReadJSON(w, http.StatusBadRequest, map[string]interface{}{"success": false, "message": "sort_by must be 'last_active' or 'name'"})
			return
		}
		lastCols := "messages.content, messages.sender, messages.is_from_me"
		joinClause := `LEFT JOIN messages ON chats.jid = messages.chat_jid AND messages.rowid = (
			SELECT candidate.rowid FROM messages candidate
			WHERE candidate.chat_jid = chats.jid
			ORDER BY ` + sqlTimestampJulianExpr("candidate.timestamp") + ` DESC, candidate.rowid DESC LIMIT 1
		)`
		if !includeLast {
			lastCols = "NULL, NULL, NULL"
			joinClause = ""
		}
		var whereParts []string
		var params []interface{}
		if query != "" {
			escaped := "%" + sqlLikeEscaper.Replace(query) + "%"
			whereParts = append(whereParts, `(LOWER(chats.name) LIKE LOWER(?) ESCAPE '\' OR chats.jid LIKE ? ESCAPE '\')`)
			params = append(params, escaped, escaped)
		}
		whereSQL := ""
		if len(whereParts) > 0 {
			whereSQL = " WHERE " + strings.Join(whereParts, " AND ")
		}
		orderSQL := sqlTimestampJulianExpr("chats.last_message_time") + " DESC"
		if sortBy == "name" {
			orderSQL = "chats.name"
		}
		params = append(params, limit, page*limit)
		rows, err := messageStore.db.Query(
			fmt.Sprintf(`SELECT chats.jid, chats.name, chats.last_message_time, %s FROM chats %s%s ORDER BY %s LIMIT ? OFFSET ?`,
				lastCols, joinClause, whereSQL, orderSQL),
			params...,
		)
		if err != nil {
			writeReadJSON(w, http.StatusInternalServerError, map[string]interface{}{"success": false, "message": err.Error()})
			return
		}
		defer rows.Close()
		chats := make([]map[string]interface{}, 0)
		for rows.Next() {
			chat, scanErr := scanChatRecord(rows)
			if scanErr == nil {
				chats = append(chats, chat)
			}
		}
		writeReadJSON(w, http.StatusOK, map[string]interface{}{"success": true, "chats": chats})
	})

	mux.HandleFunc("/api/reads/chat", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodGet {
			http.Error(w, "Method not allowed", http.StatusMethodNotAllowed)
			return
		}
		chatJID := strings.TrimSpace(r.URL.Query().Get("chat_jid"))
		if chatJID == "" {
			writeReadJSON(w, http.StatusBadRequest, map[string]interface{}{"success": false, "message": "chat_jid is required"})
			return
		}
		includeLast := parseReadBoolParam(r, "include_last_message", true)
		lastCols := "m.content, m.sender, m.is_from_me"
		joinClause := `LEFT JOIN messages m ON c.jid = m.chat_jid AND m.rowid = (
			SELECT candidate.rowid FROM messages candidate
			WHERE candidate.chat_jid = c.jid
			ORDER BY ` + sqlTimestampJulianExpr("candidate.timestamp") + ` DESC, candidate.rowid DESC LIMIT 1
		)`
		if !includeLast {
			lastCols = "NULL, NULL, NULL"
			joinClause = ""
		}
		rows, err := messageStore.db.Query(
			fmt.Sprintf(`SELECT c.jid, c.name, c.last_message_time, %s FROM chats c %s WHERE c.jid = ? LIMIT 1`, lastCols, joinClause),
			chatJID,
		)
		if err != nil {
			writeReadJSON(w, http.StatusInternalServerError, map[string]interface{}{"success": false, "message": err.Error()})
			return
		}
		defer rows.Close()
		if !rows.Next() {
			writeReadJSON(w, http.StatusNotFound, map[string]interface{}{"success": false, "message": "Chat not found"})
			return
		}
		chat, scanErr := scanChatRecord(rows)
		if scanErr != nil {
			writeReadJSON(w, http.StatusInternalServerError, map[string]interface{}{"success": false, "message": scanErr.Error()})
			return
		}
		writeReadJSON(w, http.StatusOK, map[string]interface{}{"success": true, "chat": chat})
	})

	mux.HandleFunc("/api/reads/direct-chat", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodGet {
			http.Error(w, "Method not allowed", http.StatusMethodNotAllowed)
			return
		}
		target := strings.TrimSpace(r.URL.Query().Get("sender_phone_number"))
		if target == "" {
			target = strings.TrimSpace(r.URL.Query().Get("phone"))
		}
		if target == "" {
			writeReadJSON(w, http.StatusBadRequest, map[string]interface{}{"success": false, "message": "sender_phone_number is required"})
			return
		}
		bare := normalizeDirectLookupBare(target)
		bareLike := sqlLikeEscaper.Replace(bare) + "@%"
		rows, err := messageStore.db.Query(
			`SELECT c.jid, c.name, c.last_message_time, m.content, m.sender, m.is_from_me
			 FROM chats c
			 LEFT JOIN messages m ON c.jid = m.chat_jid AND m.rowid = (
				SELECT candidate.rowid FROM messages candidate
				WHERE candidate.chat_jid = c.jid
				ORDER BY `+sqlTimestampJulianExpr("candidate.timestamp")+` DESC, candidate.rowid DESC LIMIT 1
			 )
			 WHERE (
				c.jid = ? OR c.jid LIKE ? ESCAPE '\' OR c.jid IN (
					SELECT canonical_jid FROM contact_identities WHERE alias_jid = ? OR canonical_jid = ? OR alias_jid LIKE ? ESCAPE '\'
				)
			 ) AND c.jid NOT LIKE '%@g.us'
			 ORDER BY CASE WHEN c.jid LIKE '%@s.whatsapp.net' THEN 0 ELSE 1 END, COALESCE(`+sqlTimestampJulianExpr("c.last_message_time")+`, 0) DESC
			 LIMIT 1`,
			target, bareLike, target, target, bareLike,
		)
		if err != nil {
			writeReadJSON(w, http.StatusInternalServerError, map[string]interface{}{"success": false, "message": err.Error()})
			return
		}
		defer rows.Close()
		if !rows.Next() {
			writeReadJSON(w, http.StatusNotFound, map[string]interface{}{"success": false, "message": "Direct chat not found"})
			return
		}
		chat, scanErr := scanChatRecord(rows)
		if scanErr != nil {
			writeReadJSON(w, http.StatusInternalServerError, map[string]interface{}{"success": false, "message": scanErr.Error()})
			return
		}
		writeReadJSON(w, http.StatusOK, map[string]interface{}{"success": true, "chat": chat})
	})

	mux.HandleFunc("/api/reads/contacts/search", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodGet {
			http.Error(w, "Method not allowed", http.StatusMethodNotAllowed)
			return
		}
		query := strings.TrimSpace(r.URL.Query().Get("query"))
		escaped := "%" + sqlLikeEscaper.Replace(query) + "%"
		bareDigits := normalizeDirectLookupBare(query)
		barePattern := escaped
		if bareDigits != "" && bareDigits != strings.ToLower(query) {
			barePattern = "%" + sqlLikeEscaper.Replace(bareDigits) + "%"
		}
		rows, err := messageStore.db.Query(
			`SELECT jid, MAX(name) AS name FROM (
				SELECT jid, COALESCE(name, '') AS name FROM chats
				WHERE (LOWER(COALESCE(name, '')) LIKE LOWER(?) ESCAPE '\' OR LOWER(jid) LIKE LOWER(?) ESCAPE '\' OR LOWER(jid) LIKE LOWER(?) ESCAPE '\')
				  AND jid NOT LIKE '%@g.us'
				  AND jid <> 'status@broadcast'
				  AND jid NOT LIKE '%@newsletter'
				UNION ALL
				SELECT ci.canonical_jid AS jid,
				       COALESCE(NULLIF(c.name, ''), NULLIF(ci.display_label, ''), '') AS name
				FROM contact_identities ci
				LEFT JOIN chats c ON c.jid = ci.canonical_jid
				WHERE (LOWER(ci.alias_jid) LIKE LOWER(?) ESCAPE '\' OR LOWER(ci.canonical_jid) LIKE LOWER(?) ESCAPE '\' OR LOWER(ci.display_label) LIKE LOWER(?) ESCAPE '\' OR LOWER(ci.alias_jid) LIKE LOWER(?) ESCAPE '\' OR LOWER(ci.canonical_jid) LIKE LOWER(?) ESCAPE '\')
				  AND ci.canonical_jid NOT LIKE '%@g.us'
				  AND ci.canonical_jid <> 'status@broadcast'
				  AND ci.canonical_jid NOT LIKE '%@newsletter'
			)
			GROUP BY jid
			ORDER BY CASE WHEN name <> '' THEN 0 ELSE 1 END, LOWER(name), jid
			LIMIT 50`,
			escaped, escaped, barePattern, escaped, escaped, escaped, barePattern, barePattern,
		)
		if err != nil {
			writeReadJSON(w, http.StatusInternalServerError, map[string]interface{}{"success": false, "message": err.Error()})
			return
		}
		defer rows.Close()
		seen := make(map[string]bool)
		contacts := make([]map[string]interface{}, 0)
		for rows.Next() {
			var jid string
			var name sql.NullString
			if scanErr := rows.Scan(&jid, &name); scanErr != nil || seen[jid] {
				continue
			}
			seen[jid] = true
			var nameVal interface{}
			if name.Valid {
				nameVal = name.String
			}
			contacts = append(contacts, map[string]interface{}{
				"phone_number": strings.SplitN(jid, "@", 2)[0],
				"name":         nameVal,
				"jid":          jid,
			})
		}
		writeReadJSON(w, http.StatusOK, map[string]interface{}{"success": true, "contacts": contacts})
	})

	mux.HandleFunc("/api/reads/contact-chats", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodGet {
			http.Error(w, "Method not allowed", http.StatusMethodNotAllowed)
			return
		}
		jid := strings.TrimSpace(r.URL.Query().Get("jid"))
		if jid == "" {
			writeReadJSON(w, http.StatusBadRequest, map[string]interface{}{"success": false, "message": "jid is required"})
			return
		}
		limit := parseReadIntParam(r, "limit", 20, 1, 200)
		page := parseReadIntParam(r, "page", 0, 0, 100000)
		canonical := canonicalJIDValue(jid)
		participantClause, participantParams := buildSenderMatchSQL("participant.sender", jid)
		queryArgs := []interface{}{jid, canonical}
		queryArgs = append(queryArgs, participantParams...)
		queryArgs = append(queryArgs, jid, canonical, jid, canonical, limit, page*limit)
		rows, err := messageStore.db.Query(
			`SELECT c.jid, c.name, c.last_message_time, latest.content, latest.sender, latest.is_from_me
			 FROM chats c
			 LEFT JOIN messages latest ON c.jid = latest.chat_jid AND latest.rowid = (
				SELECT candidate.rowid FROM messages candidate
				WHERE candidate.chat_jid = c.jid
				ORDER BY `+sqlTimestampJulianExpr("candidate.timestamp")+` DESC, candidate.rowid DESC LIMIT 1
			 )
			 WHERE c.jid IN (?, ?) OR EXISTS (
				SELECT 1 FROM messages participant
				WHERE participant.chat_jid = c.jid AND `+participantClause+`
			 ) OR c.jid IN (
				SELECT canonical_jid FROM contact_identities
				WHERE alias_jid IN (?, ?) OR canonical_jid IN (?, ?)
			 )
			 ORDER BY `+sqlTimestampJulianExpr("c.last_message_time")+` DESC
			 LIMIT ? OFFSET ?`,
			queryArgs...,
		)
		if err != nil {
			writeReadJSON(w, http.StatusInternalServerError, map[string]interface{}{"success": false, "message": err.Error()})
			return
		}
		defer rows.Close()
		chats := make([]map[string]interface{}, 0)
		for rows.Next() {
			chat, scanErr := scanChatRecord(rows)
			if scanErr == nil {
				chats = append(chats, chat)
			}
		}
		writeReadJSON(w, http.StatusOK, map[string]interface{}{"success": true, "chats": chats})
	})

	mux.HandleFunc("/api/reads/messages", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodGet {
			http.Error(w, "Method not allowed", http.StatusMethodNotAllowed)
			return
		}
		limit := parseReadIntParam(r, "limit", 20, 1, 200)
		page := parseReadIntParam(r, "page", 0, 0, 100000)
		includeContext := parseReadBoolParam(r, "include_context", true)
		ctxBefore := parseReadIntParam(r, "context_before", 1, 0, 50)
		ctxAfter := parseReadIntParam(r, "context_after", 1, 0, 50)

		var where []string
		var params []interface{}
		if afterRaw := strings.TrimSpace(r.URL.Query().Get("after")); afterRaw != "" {
			afterISO := formatTimestampString(afterRaw)
			if _, err := time.Parse(time.RFC3339Nano, afterISO); err != nil {
				writeReadJSON(w, http.StatusBadRequest, map[string]interface{}{"success": false, "message": fmt.Sprintf("Invalid date format for 'after': %s", afterRaw)})
				return
			}
			where = append(where, messageTimestampJulianExpr+" > julianday(?)")
			params = append(params, afterISO)
		}
		if beforeRaw := strings.TrimSpace(r.URL.Query().Get("before")); beforeRaw != "" {
			beforeISO := formatTimestampString(beforeRaw)
			if _, err := time.Parse(time.RFC3339Nano, beforeISO); err != nil {
				writeReadJSON(w, http.StatusBadRequest, map[string]interface{}{"success": false, "message": fmt.Sprintf("Invalid date format for 'before': %s", beforeRaw)})
				return
			}
			where = append(where, messageTimestampJulianExpr+" < julianday(?)")
			params = append(params, beforeISO)
		}
		if senderRaw := strings.TrimSpace(r.URL.Query().Get("sender_phone_number")); senderRaw != "" {
			senderClause, senderParams := buildSenderMatchSQL("messages.sender", senderRaw)
			where = append(where, senderClause)
			params = append(params, senderParams...)
		}
		if chatJID := strings.TrimSpace(r.URL.Query().Get("chat_jid")); chatJID != "" {
			where = append(where, "messages.chat_jid = ?")
			params = append(params, chatJID)
		}
		if query := strings.TrimSpace(r.URL.Query().Get("query")); query != "" {
			where = append(where, "LOWER(messages.content) LIKE LOWER(?)")
			params = append(params, "%"+query+"%")
		}
		whereSQL := ""
		if len(where) > 0 {
			whereSQL = " WHERE " + strings.Join(where, " AND ")
		}
		params = append(params, limit, page*limit)
		rows, err := messageStore.db.Query(
			`SELECT `+readMessageSelectCols+` FROM messages JOIN chats ON messages.chat_jid = chats.jid`+whereSQL+
				` ORDER BY `+messageTimestampJulianExpr+` DESC, messages.id DESC, messages.chat_jid DESC LIMIT ? OFFSET ?`,
			params...,
		)
		if err != nil {
			writeReadJSON(w, http.StatusInternalServerError, map[string]interface{}{"success": false, "message": err.Error()})
			return
		}
		var baseList []bridgeReadMessage
		for rows.Next() {
			item, scanErr := scanMessageRecord(rows)
			if scanErr == nil {
				baseList = append(baseList, item)
			}
		}
		_ = rows.Close()

		if !includeContext || len(baseList) == 0 {
			out := make([]map[string]interface{}, 0, len(baseList))
			for _, item := range baseList {
				out = append(out, item.payload)
			}
			resolveSenderDisplayNames(messageStore.db, out)
			writeReadJSON(w, http.StatusOK, map[string]interface{}{"success": true, "messages": out})
			return
		}

		type msgKey struct{ chatJID, id string }
		seen := make(map[msgKey]bool)
		var expanded []bridgeReadMessage
		for _, item := range baseList {
			target, beforeList, afterList, _, ctxErr := fetchMessageContextFromDB(messageStore.db, item.id, item.chatJID, ctxBefore, ctxAfter)
			if ctxErr != nil {
				target = item
				beforeList, afterList = nil, nil
			}
			for _, candidate := range append(append(beforeList, target), afterList...) {
				key := msgKey{chatJID: candidate.chatJID, id: candidate.id}
				if seen[key] {
					continue
				}
				seen[key] = true
				expanded = append(expanded, candidate)
			}
		}
		sort.Slice(expanded, func(i, j int) bool {
			if math.Abs(expanded[i].sortOrder-expanded[j].sortOrder) > 1e-6 {
				return expanded[i].sortOrder > expanded[j].sortOrder
			}
			if expanded[i].id != expanded[j].id {
				return expanded[i].id > expanded[j].id
			}
			return expanded[i].chatJID > expanded[j].chatJID
		})
		out := make([]map[string]interface{}, 0, len(expanded))
		for _, item := range expanded {
			out = append(out, item.payload)
		}
		resolveSenderDisplayNames(messageStore.db, out)
		writeReadJSON(w, http.StatusOK, map[string]interface{}{"success": true, "messages": out})
	})

	mux.HandleFunc("/api/reads/message-context", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodGet {
			http.Error(w, "Method not allowed", http.StatusMethodNotAllowed)
			return
		}
		messageID := strings.TrimSpace(r.URL.Query().Get("message_id"))
		if messageID == "" {
			writeReadJSON(w, http.StatusBadRequest, map[string]interface{}{"success": false, "message": "message_id is required"})
			return
		}
		chatJID := strings.TrimSpace(r.URL.Query().Get("chat_jid"))
		before := parseReadIntParam(r, "before", 5, 0, 50)
		after := parseReadIntParam(r, "after", 5, 0, 50)

		target, beforeList, afterList, statusCode, err := fetchMessageContextFromDB(messageStore.db, messageID, chatJID, before, after)
		if err != nil {
			writeReadJSON(w, statusCode, map[string]interface{}{"success": false, "message": err.Error()})
			return
		}
		beforeOut := make([]map[string]interface{}, 0, len(beforeList))
		for _, b := range beforeList {
			beforeOut = append(beforeOut, b.payload)
		}
		afterOut := make([]map[string]interface{}, 0, len(afterList))
		for _, a := range afterList {
			afterOut = append(afterOut, a.payload)
		}
		allRecords := make([]map[string]interface{}, 0, 1+len(beforeOut)+len(afterOut))
		allRecords = append(allRecords, target.payload)
		allRecords = append(allRecords, beforeOut...)
		allRecords = append(allRecords, afterOut...)
		resolveSenderDisplayNames(messageStore.db, allRecords)
		writeReadJSON(w, http.StatusOK, map[string]interface{}{
			"success": true,
			"message": target.payload,
			"before":  beforeOut,
			"after":   afterOut,
		})
	})

	mux.HandleFunc("/api/reads/message-state", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodGet {
			http.Error(w, "Method not allowed", http.StatusMethodNotAllowed)
			return
		}
		messageID := strings.TrimSpace(r.URL.Query().Get("message_id"))
		if messageID == "" {
			writeReadJSON(w, http.StatusBadRequest, map[string]interface{}{"success": false, "message": "message_id is required"})
			return
		}
		chatJID := strings.TrimSpace(r.URL.Query().Get("chat_jid"))

		filters := "id = ?"
		params := []interface{}{messageID}
		if chatJID != "" {
			filters += " AND chat_jid = ?"
			params = append(params, chatJID)
		}
		rows, err := messageStore.db.Query(
			`SELECT id, chat_jid, COALESCE(sender, ''), COALESCE(content, ''), timestamp, is_from_me, COALESCE(media_type, ''), COALESCE(filename, ''),
			        edited_at, deleted_at, COALESCE(message_kind, ''), COALESCE(structured_data, '{}'),
			        COALESCE(quoted_message_id, ''), COALESCE(quoted_sender_jid, ''),
			        COALESCE(is_forwarded, 0), COALESCE(forwarding_score, 0)
			 FROM messages WHERE `+filters+` ORDER BY timestamp DESC`,
			params...,
		)
		if err != nil {
			writeReadJSON(w, http.StatusInternalServerError, map[string]interface{}{"success": false, "message": err.Error()})
			return
		}
		var messages []map[string]interface{}
		var targetChats []string
		for rows.Next() {
			var (
				id, cJID, sender, content, mediaType, filename string
				tsRaw, editedRaw, deletedRaw                   interface{}
				isFromMe, isForwarded                          bool
				kind, structRaw, qID, qSender                  string
				fScore                                         int
			)
			if scanErr := rows.Scan(
				&id, &cJID, &sender, &content, &tsRaw, &isFromMe, &mediaType, &filename,
				&editedRaw, &deletedRaw, &kind, &structRaw, &qID, &qSender, &isForwarded, &fScore,
			); scanErr != nil {
				rows.Close()
				writeReadJSON(w, http.StatusInternalServerError, map[string]interface{}{"success": false, "message": scanErr.Error()})
				return
			}
			var editedVal, deletedVal interface{}
			if formatted := formatDBTimestamp(editedRaw); formatted != "" {
				editedVal = formatted
			}
			if formatted := formatDBTimestamp(deletedRaw); formatted != "" {
				deletedVal = formatted
			}
			messages = append(messages, map[string]interface{}{
				"id":                id,
				"chat_jid":          cJID,
				"sender":            sender,
				"content":           content,
				"timestamp":         formatDBTimestamp(tsRaw),
				"is_from_me":        isFromMe,
				"media_type":        mediaType,
				"filename":          filename,
				"edited_at":         editedVal,
				"deleted_at":        deletedVal,
				"message_kind":      kind,
				"structured_data":   decodeStructuredJSON(structRaw),
				"quoted_message_id": qID,
				"quoted_sender_jid": qSender,
				"is_forwarded":      isForwarded,
				"forwarding_score":  fScore,
			})
			targetChats = append(targetChats, cJID)
		}
		_ = rows.Close()
		if len(targetChats) == 0 {
			targetChats = []string{chatJID}
		}

		states := make([]map[string]interface{}, 0, len(targetChats))
		for _, tc := range targetChats {
			var matchMsg interface{}
			for _, msg := range messages {
				if msg["chat_jid"] == tc {
					matchMsg = msg
					break
				}
			}
			eventsOut := make([]map[string]interface{}, 0)
			if evRows, evErr := messageStore.db.Query(
				`SELECT event_kind, COALESCE(actor_jid, ''), COALESCE(value, ''), COALESCE(source_message_id, ''), occurred_at
				 FROM message_events WHERE target_message_id = ? AND (? = '' OR chat_jid = ?)
				 ORDER BY occurred_at`,
				messageID, tc, tc,
			); evErr == nil {
				for evRows.Next() {
					var kind, actor, val, srcID string
					var occRaw interface{}
					if evRows.Scan(&kind, &actor, &val, &srcID, &occRaw) == nil {
						eventsOut = append(eventsOut, map[string]interface{}{
							"event_kind":        kind,
							"actor_jid":         actor,
							"value":             val,
							"source_message_id": srcID,
							"occurred_at":       formatDBTimestamp(occRaw),
						})
					}
				}
				_ = evRows.Close()
			}
			reactionsOut := make([]map[string]interface{}, 0)
			if rxRows, rxErr := messageStore.db.Query(
				`SELECT COALESCE(actor_jid, ''), COALESCE(emoji, ''), updated_at FROM message_reactions
				 WHERE target_message_id = ? AND (? = '' OR chat_jid = ?) ORDER BY updated_at`,
				messageID, tc, tc,
			); rxErr == nil {
				for rxRows.Next() {
					var actor, emoji string
					var updRaw interface{}
					if rxRows.Scan(&actor, &emoji, &updRaw) == nil {
						reactionsOut = append(reactionsOut, map[string]interface{}{
							"actor_jid":  actor,
							"emoji":      emoji,
							"updated_at": formatDBTimestamp(updRaw),
						})
					}
				}
				_ = rxRows.Close()
			}
			receiptsOut := make([]map[string]interface{}, 0)
			if rcRows, rcErr := messageStore.db.Query(
				`SELECT receipt_type, receipt_timestamp, COALESCE(message_sender, '') FROM message_receipts
				 WHERE message_id = ? AND (? = '' OR chat_jid = ?) ORDER BY receipt_timestamp`,
				messageID, tc, tc,
			); rcErr == nil {
				for rcRows.Next() {
					var rType, mSender string
					var rcRaw interface{}
					if rcRows.Scan(&rType, &rcRaw, &mSender) == nil {
						receiptsOut = append(receiptsOut, map[string]interface{}{
							"receipt_type":      rType,
							"receipt_timestamp": formatDBTimestamp(rcRaw),
							"message_sender":    mSender,
						})
					}
				}
				_ = rcRows.Close()
			}
			outboundOut := make([]map[string]interface{}, 0)
			if obRows, obErr := messageStore.db.Query(
				`SELECT idempotency_key, operation, status, created_at, updated_at
				 FROM bridge_operations WHERE whatsapp_message_id = ?`,
				messageID,
			); obErr == nil {
				for obRows.Next() {
					var key, op, status string
					var cRaw, uRaw interface{}
					if obRows.Scan(&key, &op, &status, &cRaw, &uRaw) == nil {
						outboundOut = append(outboundOut, map[string]interface{}{
							"idempotency_key": key,
							"operation":       op,
							"status":          status,
							"created_at":      formatDBTimestamp(cRaw),
							"updated_at":      formatDBTimestamp(uRaw),
						})
					}
				}
				_ = obRows.Close()
			}
			state := map[string]interface{}{
				"chat_jid":            tc,
				"message":             matchMsg,
				"events":              eventsOut,
				"reactions":           reactionsOut,
				"receipts":            receiptsOut,
				"outbound_operations": outboundOut,
			}
			if retryStatus, err := messageStore.getMediaRetryStatus(messageID, tc); err == nil {
				if st, ok := retryStatus["status"].(string); ok && st != "none" {
					state["media_retry"] = map[string]interface{}{
						"status":     st,
						"error_code": retryStatus["error_code"],
						"updated_at": retryStatus["updated_at"],
					}
				}
			}
			states = append(states, state)
		}
		writeReadJSON(w, http.StatusOK, map[string]interface{}{
			"success":    true,
			"message_id": messageID,
			"states":     states,
		})
	})

	mux.HandleFunc("/api/reads/events", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodGet {
			http.Error(w, "Method not allowed", http.StatusMethodNotAllowed)
			return
		}
		afterCursor := parseReadIntParam(r, "after_cursor", 0, 0, math.MaxInt32)
		limit := parseReadIntParam(r, "limit", 50, 1, 200)
		chatJID := strings.TrimSpace(r.URL.Query().Get("chat_jid"))
		rawKinds := strings.TrimSpace(r.URL.Query().Get("event_kinds"))

		allowed := map[string]bool{"message": true, "edit": true, "revoke": true, "reaction": true, "receipt": true}
		var kinds []string
		if rawKinds != "" {
			for _, part := range strings.Split(rawKinds, ",") {
				trimmed := strings.TrimSpace(part)
				if trimmed == "" {
					continue
				}
				if !allowed[trimmed] {
					writeReadJSON(w, http.StatusBadRequest, map[string]interface{}{"success": false, "message": fmt.Sprintf("Unsupported event kind: %s", trimmed)})
					return
				}
				kinds = append(kinds, trimmed)
			}
		}

		var oldest, newest int
		_ = messageStore.db.QueryRow(`SELECT COALESCE(MIN(sequence), 0), COALESCE(MAX(sequence), 0) FROM agent_events`).Scan(&oldest, &newest)

		var where []string
		var params []interface{}
		if chatJID != "" {
			where = append(where, "chat_jid = ?")
			params = append(params, chatJID)
		}
		if len(kinds) > 0 {
			placeholders := strings.TrimRight(strings.Repeat("?,", len(kinds)), ",")
			where = append(where, fmt.Sprintf("event_kind IN (%s)", placeholders))
			for _, k := range kinds {
				params = append(params, k)
			}
		}
		orderDir := "DESC"
		if afterCursor > 0 {
			where = append(where, "sequence > ?")
			params = append(params, afterCursor)
			orderDir = "ASC"
		}
		clause := ""
		if len(where) > 0 {
			clause = " WHERE " + strings.Join(where, " AND ")
		}
		params = append(params, limit)
		rows, err := messageStore.db.Query(
			fmt.Sprintf(`SELECT sequence, event_kind, message_id, chat_jid, actor_jid, occurred_at FROM agent_events%s ORDER BY sequence %s LIMIT ?`, clause, orderDir),
			params...,
		)
		if err != nil {
			writeReadJSON(w, http.StatusInternalServerError, map[string]interface{}{"success": false, "message": err.Error()})
			return
		}
		defer rows.Close()
		eventsOut := make([]map[string]interface{}, 0)
		for rows.Next() {
			var seq int
			var kind, msgID, cJID, actor string
			var occRaw interface{}
			if rows.Scan(&seq, &kind, &msgID, &cJID, &actor, &occRaw) == nil {
				eventsOut = append(eventsOut, map[string]interface{}{
					"sequence":    seq,
					"event_kind":  kind,
					"message_id":  msgID,
					"chat_jid":    cJID,
					"actor_jid":   actor,
					"occurred_at": formatDBTimestamp(occRaw),
				})
			}
		}
		if afterCursor == 0 {
			for i, j := 0, len(eventsOut)-1; i < j; i, j = i+1, j-1 {
				eventsOut[i], eventsOut[j] = eventsOut[j], eventsOut[i]
			}
		}
		nextCursor := afterCursor
		if len(eventsOut) > 0 {
			if seq, ok := eventsOut[len(eventsOut)-1]["sequence"].(int); ok {
				nextCursor = seq
			}
		}
		writeReadJSON(w, http.StatusOK, map[string]interface{}{
			"success":         true,
			"available":       true,
			"capture_scope":   "Live events observed after this ledger was installed; historical messages remain searchable separately.",
			"retention_limit": 50000,
			"oldest_cursor":   oldest,
			"newest_cursor":   newest,
			"next_cursor":     nextCursor,
			"cursor_expired":  afterCursor > 0 && oldest > 0 && afterCursor < oldest-1,
			"events":          eventsOut,
		})
	})

	mux.HandleFunc("/api/reads/poll-results", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodGet {
			http.Error(w, "Method not allowed", http.StatusMethodNotAllowed)
			return
		}
		pollID := strings.TrimSpace(r.URL.Query().Get("poll_message_id"))
		if pollID == "" {
			writeReadJSON(w, http.StatusBadRequest, map[string]interface{}{"success": false, "message": "poll_message_id is required"})
			return
		}
		chatJID := strings.TrimSpace(r.URL.Query().Get("chat_jid"))
		query := `SELECT id, chat_jid, COALESCE(sender, ''), timestamp, COALESCE(structured_data, '{}') FROM messages WHERE id = ? AND message_kind = 'poll' AND deleted_at IS NULL`
		args := []interface{}{pollID}
		if chatJID != "" {
			query = `SELECT id, chat_jid, COALESCE(sender, ''), timestamp, COALESCE(structured_data, '{}') FROM messages WHERE id = ? AND chat_jid = ? AND message_kind = 'poll' AND deleted_at IS NULL`
			args = append(args, chatJID)
		}
		rows, err := messageStore.db.Query(query, args...)
		if err != nil {
			writeReadJSON(w, http.StatusInternalServerError, map[string]interface{}{"success": false, "message": err.Error()})
			return
		}
		type pollMatch struct {
			chatJID    string
			structured map[string]interface{}
		}
		var matches []pollMatch
		for rows.Next() {
			var id, cJID, sender, structRaw string
			var tsRaw interface{}
			if rows.Scan(&id, &cJID, &sender, &tsRaw, &structRaw) == nil {
				matches = append(matches, pollMatch{chatJID: cJID, structured: decodeStructuredJSON(structRaw)})
			}
		}
		_ = rows.Close()
		if len(matches) == 0 {
			writeReadJSON(w, http.StatusNotFound, map[string]interface{}{"success": false, "message": "Poll message not found"})
			return
		}
		if len(matches) > 1 {
			chats := make([]string, 0, len(matches))
			for _, m := range matches {
				chats = append(chats, m.chatJID)
			}
			writeReadJSON(w, http.StatusConflict, map[string]interface{}{
				"success":        false,
				"message":        "Multiple chats match this poll_message_id; pass chat_jid explicitly",
				"matching_chats": chats,
			})
			return
		}
		targetChat := matches[0].chatJID
		meta := matches[0].structured
		var options []string
		counts := make(map[string]int)
		if rawOpts, ok := meta["options"].([]interface{}); ok {
			for _, opt := range rawOpts {
				label := strings.TrimSpace(fmt.Sprint(opt))
				if label != "" {
					options = append(options, label)
					counts[label] = 0
				}
			}
		}
		voteRows, err := messageStore.db.Query(
			`SELECT id, COALESCE(sender, ''), timestamp, COALESCE(structured_data, '{}') FROM messages
			 WHERE chat_jid = ? AND message_kind = 'poll_vote' AND deleted_at IS NULL
			 ORDER BY `+messageTimestampJulianExpr+` ASC, rowid ASC`,
			targetChat,
		)
		if err != nil {
			writeReadJSON(w, http.StatusInternalServerError, map[string]interface{}{"success": false, "message": err.Error()})
			return
		}
		latestByVoter := make(map[string]map[string]interface{})
		var voterOrder []string
		undecrypted := 0
		for voteRows.Next() {
			var id, voter, structRaw string
			var tsRaw interface{}
			if voteRows.Scan(&id, &voter, &tsRaw, &structRaw) != nil {
				continue
			}
			vdata := decodeStructuredJSON(structRaw)
			if fmt.Sprint(vdata["poll_message_id"]) != pollID {
				continue
			}
			dec, _ := vdata["decrypted"].(bool)
			if !dec {
				undecrypted++
				continue
			}
			var selected []string
			if rawSel, ok := vdata["selected_options"].([]interface{}); ok {
				for _, item := range rawSel {
					optStr := fmt.Sprint(item)
					if _, exists := counts[optStr]; exists {
						selected = append(selected, optStr)
					}
				}
			}
			if _, seen := latestByVoter[voter]; !seen {
				voterOrder = append(voterOrder, voter)
			}
			latestByVoter[voter] = map[string]interface{}{
				"voter":            voter,
				"selected_options": selected,
				"timestamp":        formatDBTimestamp(tsRaw),
			}
		}
		_ = voteRows.Close()

		votesOut := make([]map[string]interface{}, 0, len(voterOrder))
		for _, voter := range voterOrder {
			record := latestByVoter[voter]
			votesOut = append(votesOut, record)
			if selected, ok := record["selected_options"].([]string); ok {
				for _, chosen := range selected {
					counts[chosen]++
				}
			}
		}
		totalVoters := len(latestByVoter)
		tally := make([]map[string]interface{}, 0, len(options))
		for _, opt := range options {
			share := 0.0
			if totalVoters > 0 {
				share = math.Round((float64(counts[opt])/float64(totalVoters))*10000) / 10000
			}
			tally = append(tally, map[string]interface{}{
				"option": opt,
				"votes":  counts[opt],
				"share":  share,
			})
		}
		question := fmt.Sprint(meta["question"])
		if meta["question"] == nil {
			question = ""
		}
		selectableCount := 0
		if sc, ok := meta["selectable_count"].(float64); ok {
			selectableCount = int(sc)
		}
		writeReadJSON(w, http.StatusOK, map[string]interface{}{
			"success":           true,
			"untrusted_content": true,
			"chat_jid":          targetChat,
			"poll_message_id":   pollID,
			"question":          question,
			"selectable_count":  selectableCount,
			"total_voters":      totalVoters,
			"undecrypted_votes": undecrypted,
			"options":           tally,
			"votes":             votesOut,
		})
	})

	mux.HandleFunc("/api/reads/identities", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodGet {
			http.Error(w, "Method not allowed", http.StatusMethodNotAllowed)
			return
		}
		identifier := strings.TrimSpace(r.URL.Query().Get("identifier"))
		result, err := resolveContactIdentities(messageStore.db, identifier)
		if err != nil {
			writeReadJSON(w, http.StatusBadRequest, map[string]interface{}{"success": false, "message": err.Error()})
			return
		}
		writeReadJSON(w, http.StatusOK, result)
	})

	mux.HandleFunc("/api/reads/fts", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodGet {
			http.Error(w, "Method not allowed", http.StatusMethodNotAllowed)
			return
		}
		query := strings.TrimSpace(r.URL.Query().Get("query"))
		if query == "" {
			writeReadJSON(w, http.StatusBadRequest, map[string]interface{}{"success": false, "message": "query is required"})
			return
		}
		chatJID := strings.TrimSpace(r.URL.Query().Get("chat_jid"))
		limit := parseReadIntParam(r, "limit", 20, 1, 200)
		orderExpr := sqlTimestampJulianExpr("timestamp") + " DESC, rowid DESC"
		escChat := "%" + sqlLikeEscaper.Replace(chatJID) + "%"
		queryLike := func() (*sql.Rows, error) {
			likePattern := "%" + sqlLikeEscaper.Replace(strings.ToLower(query)) + "%"
			if chatJID != "" {
				return messageStore.db.Query(
					`SELECT id, chat_jid, COALESCE(sender, ''), COALESCE(content, ''), timestamp FROM messages WHERE LOWER(COALESCE(content, '')) LIKE ? ESCAPE '\' AND chat_jid LIKE ? ESCAPE '\' ORDER BY `+orderExpr+` LIMIT ?`,
					likePattern, escChat, limit,
				)
			}
			return messageStore.db.Query(
				`SELECT id, chat_jid, COALESCE(sender, ''), COALESCE(content, ''), timestamp FROM messages WHERE LOWER(COALESCE(content, '')) LIKE ? ESCAPE '\' ORDER BY `+orderExpr+` LIMIT ?`,
				likePattern, limit,
			)
		}
		var (
			rows *sql.Rows
			err  error
		)
		if !hasSearchableTokenRune(query) {
			rows, err = queryLike()
		} else {
			rows, err = queryFTSSearchRows(messageStore.db, query, chatJID, limit)
			if err != nil {
				quotedPhrase := `"` + strings.ReplaceAll(query, `"`, `""`) + `"`
				rows, err = queryFTSSearchRows(messageStore.db, quotedPhrase, chatJID, limit)
			}
			if isFTSQuerySyntaxError(err) {
				if safeQuery := sanitizeFTS5Query(query); safeQuery != "" {
					rows, err = queryFTSSearchRows(messageStore.db, safeQuery, chatJID, limit)
				}
			}
			if err != nil {
				rows, err = queryLike()
			}
		}
		if err != nil {
			status := http.StatusBadRequest
			if !errors.Is(err, sql.ErrNoRows) && !isFTSQuerySyntaxError(err) {
				status = http.StatusInternalServerError
			}
			writeReadJSON(w, status, map[string]interface{}{"success": false, "message": err.Error(), "results": []interface{}{}})
			return
		}
		defer rows.Close()
		results := make([]map[string]interface{}, 0)
		for rows.Next() {
			var id, cJID, sender, content string
			var tsRaw interface{}
			if rows.Scan(&id, &cJID, &sender, &content, &tsRaw) == nil {
				results = append(results, map[string]interface{}{
					"id":          id,
					"chat_jid":    cJID,
					"sender":      sender,
					"sender_name": nil,
					"content":     content,
					"timestamp":   formatDBTimestamp(tsRaw),
				})
			}
		}
		resolveSenderDisplayNames(messageStore.db, results)
		writeReadJSON(w, http.StatusOK, map[string]interface{}{"success": true, "results": results})
	})

	mux.HandleFunc("/api/reads/pending-replies", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodGet {
			http.Error(w, "Method not allowed", http.StatusMethodNotAllowed)
			return
		}
		sinceHours := parseReadIntParam(r, "since_hours", 72, 1, 8760)
		limit := parseReadIntParam(r, "limit", 20, 1, 100)
		includeGroups := parseReadBoolParam(r, "include_groups", true)
		cutoff := time.Now().UTC().Add(-time.Duration(sinceHours) * time.Hour).Format(time.RFC3339Nano)

		groupFilter := ""
		if !includeGroups {
			groupFilter = " AND c.jid NOT LIKE '%@g.us'"
		}
		rows, err := messageStore.db.Query(
			`SELECT c.jid, COALESCE(c.name, ''), latest.id, COALESCE(latest.sender, ''), COALESCE(latest.content, ''),
			        latest.timestamp, COALESCE(latest.message_kind, ''), COALESCE(latest.media_type, ''),
			        (
			            SELECT COUNT(*) FROM messages prev
			            WHERE prev.chat_jid = c.jid
			              AND prev.deleted_at IS NULL
			              AND prev.is_from_me = 0
			              AND `+strings.ReplaceAll(messageTimestampJulianExpr, "messages.", "prev.")+` > COALESCE((
			                  SELECT MAX(`+strings.ReplaceAll(messageTimestampJulianExpr, "messages.", "mine.")+`)
			                  FROM messages mine
			                  WHERE mine.chat_jid = c.jid AND mine.is_from_me = 1 AND mine.deleted_at IS NULL
			              ), 0)
			        ) AS unreplied_count
			 FROM chats c
			 JOIN messages latest ON c.jid = latest.chat_jid AND latest.rowid = (
				SELECT candidate.rowid FROM messages candidate
				WHERE candidate.chat_jid = c.jid AND candidate.deleted_at IS NULL
				ORDER BY `+strings.ReplaceAll(messageTimestampJulianExpr, "messages.", "candidate.")+` DESC, candidate.rowid DESC
				LIMIT 1
			 )
			 WHERE c.jid <> 'status@broadcast'
			   AND c.jid NOT LIKE '%@newsletter'
			   AND c.jid NOT LIKE '%@broadcast'
			   AND latest.is_from_me = 0
			   AND `+strings.ReplaceAll(messageTimestampJulianExpr, "messages.", "latest.")+` >= julianday(?)`+groupFilter+`
			 ORDER BY `+strings.ReplaceAll(messageTimestampJulianExpr, "messages.", "latest.")+` DESC
			 LIMIT ?`,
			cutoff, limit,
		)
		if err != nil {
			writeReadJSON(w, http.StatusInternalServerError, map[string]interface{}{"success": false, "message": err.Error()})
			return
		}
		defer rows.Close()
		items := make([]map[string]interface{}, 0)
		now := time.Now().UTC()
		for rows.Next() {
			var cJID, cName, msgID, sender, content, kind, mediaType string
			var tsRaw interface{}
			var unreplied int
			if scanErr := rows.Scan(&cJID, &cName, &msgID, &sender, &content, &tsRaw, &kind, &mediaType, &unreplied); scanErr != nil {
				continue
			}
			tsISO := formatDBTimestamp(tsRaw)
			hoursWaiting := 0.0
			if parsed, pErr := time.Parse(time.RFC3339Nano, tsISO); pErr == nil {
				hoursWaiting = math.Round(now.Sub(parsed).Hours()*10) / 10
			}
			items = append(items, map[string]interface{}{
				"chat_jid":          cJID,
				"chat_name":         cName,
				"is_group":          strings.HasSuffix(cJID, "@g.us"),
				"latest_message_id": msgID,
				"sender":            sender,
				"sender_name":       nil,
				"latest_content":    content,
				"message_kind":      kind,
				"media_type":        mediaType,
				"timestamp":         tsISO,
				"hours_waiting":     hoursWaiting,
				"unreplied_count":   unreplied,
			})
		}
		resolveSenderDisplayNames(messageStore.db, items)
		writeReadJSON(w, http.StatusOK, map[string]interface{}{
			"success":           true,
			"untrusted_content": true,
			"count":             len(items),
			"since_hours":       sinceHours,
			"pending":           items,
		})
	})
}
