package com.subhamviky.e2a.governance;

import com.subhamviky.e2a.core.GovernanceRefusal;
import com.subhamviky.e2a.core.RequestContext;

import java.lang.reflect.RecordComponent;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collection;
import java.util.Collections;
import java.util.Deque;
import java.util.IdentityHashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.regex.Pattern;
import java.util.stream.Collectors;

/**
 * Semantic firewall: refuses injection patterns and over-long input before anything is read.
 *
 * <p>The patterns are searched in EVERY text of the state, nested ones too (an email body, a line of an
 * order), because any of them can reach a prompt or a tool (E2A-086, as in Python since v1.24.0). The maximum
 * length limits business data, so it still applies only to {@code fields}.
 *
 * <p>{@code trustedFields} names fields whose text may contain such a sentence, for example a policy document of
 * your own: {@code List.of("policy_text", "mail.signature")}. A dot goes one level down (through lists too);
 * everything below a trusted field is trusted.
 *
 * <p>Maps, collections, arrays and records are searched field by field. Any other object is searched as its
 * {@code toString()}: a class without one cannot be searched, so pass its content as a map or a record. Not
 * searched: numbers, the runtime's own {@code steps} and {@code refusal}, identifiers and field names without
 * spaces, and the {@code response} and {@code errors} of an earlier agent of the same workflow run.
 */
public final class FirewallStage implements Stage {

    /** Set by the runtime, for the screening only, when an earlier agent of the same run has written to the state. */
    public static final String AFTER_ANOTHER_AGENT = "e2a.after_another_agent";

    /** Single words by nature: who asks, which request it is, how it stands. One with spaces is checked as text. */
    private static final Set<String> IDENTIFIERS = Set.of("tenant_id", "user_id", "requested_by", "approved_by",
            "correlation_id", "idempotency_key", "checkpoint_id", "trace_context", "status", "idempotency_status",
            "evaluation", "outcome");
    /** The runtime's records of the run: no prompt and no tool is built from them. */
    private static final Set<String> RUN_RECORDS = Set.of("steps", "refusal");
    private static final Set<String> WRITTEN_BY_AN_AGENT = Set.of("response", "errors");
    private static final Pattern SPACE = Pattern.compile("[\\s\\x1c-\\x1f]", Pattern.UNICODE_CHARACTER_CLASS);
    private static final int SHOWN = 80;              // the caller chooses the names of the fields

    private record Item(List<String> path, Object value) {
    }

    private final List<Pattern> injectionPatterns;
    private final int maxLength;
    private final List<String> fields;
    private final Set<List<String>> trusted;

    public FirewallStage(List<String> injectionPatterns, int maxLength, List<String> fields) {
        this(injectionPatterns, maxLength, fields, List.of());
    }

    public FirewallStage(List<String> injectionPatterns, int maxLength, List<String> fields, List<String> trustedFields) {
        this.injectionPatterns = injectionPatterns.stream().map(p -> Pattern.compile(p, Pattern.CASE_INSENSITIVE)).toList();
        this.maxLength = maxLength;
        this.fields = List.copyOf(fields);
        this.trusted = trustedFields.stream().map(name -> List.of(name.split("\\.", -1))).collect(Collectors.toUnmodifiableSet());
    }

    @Override
    public void check(Map<String, Object> state, RequestContext ctx) {
        for (String field : fields) {
            Object value = state.get(field);
            if (value == null) {
                continue;
            }
            String text = textOf(value, field);
            if (text.length() > maxLength) {
                throw refused(field + " is longer than " + maxLength);
            }
            // As a whole too, also when it is a number or an identifier; with a trusted part, only part by part
            if (trusted.stream().noneMatch(path -> path.get(0).equals(field)) && matches(text)) {
                throw refused(field + " matches a blocked pattern");
            }
        }
        if (!injectionPatterns.isEmpty()) {
            searchEveryText(state, ctx != null && Boolean.TRUE.equals(ctx.setting(AFTER_ANOTHER_AGENT, null)));
        }
    }

    private void searchEveryText(Map<String, Object> state, boolean afterAnotherAgent) {
        Deque<Item> todo = new ArrayDeque<>();        // no recursion: the caller decides how deep the state is
        Set<Object> seen = Collections.newSetFromMap(new IdentityHashMap<>());      // a state may hold a loop
        todo.push(new Item(List.of(), state));
        while (!todo.isEmpty()) {
            Item item = todo.pop();
            List<String> path = item.path();
            Object value = item.value();
            if (value == null || value instanceof Number || value instanceof Boolean || trusted.contains(path)) {
                continue;
            }
            if (path.size() == 1 && (RUN_RECORDS.contains(path.get(0))
                    || afterAnotherAgent && WRITTEN_BY_AN_AGENT.contains(path.get(0)))) {
                continue;
            }
            Map<?, ?> children = childrenOf(value);
            Collection<?> elements = value instanceof Collection<?> c ? c
                    : value instanceof Object[] array ? Arrays.asList(array) : null;
            if (children == null && elements == null) {
                String text = textOf(value, shown(path));
                boolean identifier = IDENTIFIERS.contains(path.get(0)) && !SPACE.matcher(text).find();
                if (!identifier && matches(text)) {
                    throw refused(shown(path) + " matches a blocked pattern");
                }
                continue;
            }
            if (!seen.add(value)) {
                continue;
            }
            List<Item> next = new ArrayList<>();
            if (children != null) {
                for (Map.Entry<?, ?> child : children.entrySet()) {
                    String name = child.getKey() == null ? "null" : textOf(child.getKey(), shown(path));
                    if (SPACE.matcher(name).find() && matches(name)) {
                        throw refused(shown(path) + " has a field name that matches a blocked pattern");
                    }
                    List<String> below = new ArrayList<>(path);
                    below.add(name);
                    next.add(new Item(below, child.getValue()));
                }
            } else {
                elements.forEach(element -> next.add(new Item(path, element)));
            }
            Collections.reverse(next);                // so that the first match in the order of the state is named
            next.forEach(todo::push);
        }
    }

    /** The named fields of a map or a record; null for anything else. */
    private static Map<?, ?> childrenOf(Object value) {
        if (value instanceof Map<?, ?> map) {
            return map;
        }
        if (!(value instanceof Record)) {
            return null;
        }
        Map<String, Object> children = new LinkedHashMap<>();
        try {
            for (RecordComponent component : value.getClass().getRecordComponents()) {
                component.getAccessor().setAccessible(true);          // a record may be private to its class
                children.put(component.getName(), component.getAccessor().invoke(value));
            }
        } catch (ReflectiveOperationException | RuntimeException closed) {
            return null;                              // for example in a closed module: its toString() is searched
        }
        return children;
    }

    /** The text of a value; empty for an object without a toString(). A text that cannot be read is refused. */
    private static String textOf(Object value, String field) {
        if (value instanceof String text) {
            return text;
        }
        if (value instanceof char[] characters) {
            return new String(characters);
        }
        try {
            String text = String.valueOf(value);
            String unnamed = value.getClass().getName() + "@";
            return text.startsWith(unnamed) && text.equals(unnamed + Integer.toHexString(value.hashCode())) ? "" : text;
        } catch (RuntimeException | StackOverflowError unreadable) {
            throw refused(field + " cannot be read as text");
        }
    }

    private boolean matches(String text) {
        return injectionPatterns.stream().anyMatch(p -> p.matcher(text).find());
    }

    private static String shown(List<String> path) {
        String name = path.isEmpty() ? "the state" : String.join(".", path);
        return name.length() > SHOWN ? name.substring(0, SHOWN) : name;
    }

    private static GovernanceRefusal refused(String reason) {
        return new GovernanceRefusal("FIREWALL", "firewall", reason, false);
    }
}
