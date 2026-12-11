import java.io.*;
import java.util.*;
import java.text.SimpleDateFormat;

/**
 * RiceDeveRunner — Java CLI wrapper for RiceDeve algorithm.
 *
 * Reads a JSON request from stdin, calls RiceDeve.GetDeve(), writes JSON result to stdout.
 * All errors are written to stderr; stdout is always valid JSON on success.
 *
 * Input JSON format (stdin):
 * {
 *   "weather_yad":   [2000001, 2000002, ...],   // YearAndDay integers
 *   "weather_tmax":  [89, 73, ...],              // tmax * 10, integer
 *   "weather_tmin":  [35, 31, ...],              // tmin * 10, integer
 *   "sowing_yad":    2000158,
 *   "transplant_yad": 0,
 *   "params": [2.5, 31.35, 30.6, 2.36, 8.09, 0.751, 0.905, 5.0, 0.42, 0.0, 0.0]
 * }
 *
 * Output JSON format (stdout):
 * {
 *   "ok": true,
 *   "result": [2000158, 2000162, 0, 2000198, 2000226, 2000242, 2000246, 2000249, 2000259, 2000294],
 *   "error": null
 * }
 */
public class RiceDeveRunner {

    public static void main(String[] args) {
        try {
            // Read all stdin
            StringBuilder sb = new StringBuilder();
            BufferedReader br = new BufferedReader(new InputStreamReader(System.in, "UTF-8"));
            String line;
            while ((line = br.readLine()) != null) {
                sb.append(line);
            }
            String json = sb.toString().trim();

            // Parse JSON manually (no third-party deps)
            int[] weatherYad  = parseIntArray(json, "weather_yad");
            int[] weatherTmax = parseIntArray(json, "weather_tmax");
            int[] weatherTmin = parseIntArray(json, "weather_tmin");
            int sowingYad     = parseInt(json, "sowing_yad");
            int transplantYad = parseInt(json, "transplant_yad");
            double[] params   = parseDoubleArray(json, "params");

            if (weatherYad.length != weatherTmax.length || weatherYad.length != weatherTmin.length) {
                throw new IllegalArgumentException("weather arrays must have equal length");
            }
            if (params.length != 11) {
                throw new IllegalArgumentException("params must have exactly 11 elements, got " + params.length);
            }

            int n = weatherYad.length;
            int[][] weather = new int[3][n];
            weather[0] = weatherYad;
            weather[1] = weatherTmax;
            weather[2] = weatherTmin;

            int[] plant = { sowingYad, transplantYad };

            org.netcia.cropgrow.RiceDeve model = new org.netcia.cropgrow.RiceDeve();
            int[] result = model.GetDeve(weather, plant, params);

            // Build output JSON
            StringBuilder out = new StringBuilder();
            out.append("{\"ok\":true,\"result\":[");
            for (int i = 0; i < result.length; i++) {
                if (i > 0) out.append(",");
                out.append(result[i]);
            }
            out.append("],\"error\":null}");
            System.out.println(out.toString());

        } catch (Exception e) {
            String msg = e.getMessage() == null ? e.getClass().getName() : e.getMessage();
            // Escape quotes in message
            msg = msg.replace("\\", "\\\\").replace("\"", "\\\"");
            System.out.println("{\"ok\":false,\"result\":null,\"error\":\"" + msg + "\"}");
            System.exit(1);
        }
    }

    // ---- Minimal JSON parsers (no third-party deps) ----

    private static int[] parseIntArray(String json, String key) {
        String arr = extractArrayStr(json, key);
        if (arr.trim().equals("[]")) return new int[0];
        String[] parts = arr.split(",");
        int[] result = new int[parts.length];
        for (int i = 0; i < parts.length; i++) {
            result[i] = Integer.parseInt(parts[i].trim());
        }
        return result;
    }

    private static double[] parseDoubleArray(String json, String key) {
        String arr = extractArrayStr(json, key);
        if (arr.trim().equals("[]")) return new double[0];
        String[] parts = arr.split(",");
        double[] result = new double[parts.length];
        for (int i = 0; i < parts.length; i++) {
            result[i] = Double.parseDouble(parts[i].trim());
        }
        return result;
    }

    private static String extractArrayStr(String json, String key) {
        String search = "\"" + key + "\"";
        int idx = json.indexOf(search);
        if (idx < 0) throw new IllegalArgumentException("key not found: " + key);
        int start = json.indexOf('[', idx + search.length());
        if (start < 0) throw new IllegalArgumentException("array not found for key: " + key);
        int depth = 0;
        int end = start;
        for (int i = start; i < json.length(); i++) {
            if (json.charAt(i) == '[') depth++;
            else if (json.charAt(i) == ']') {
                depth--;
                if (depth == 0) { end = i; break; }
            }
        }
        return json.substring(start + 1, end);
    }

    private static int parseInt(String json, String key) {
        String search = "\"" + key + "\"";
        int idx = json.indexOf(search);
        if (idx < 0) throw new IllegalArgumentException("key not found: " + key);
        int colon = json.indexOf(':', idx + search.length());
        int start = colon + 1;
        while (start < json.length() && (json.charAt(start) == ' ' || json.charAt(start) == '\t')) start++;
        int end = start;
        while (end < json.length() && (Character.isDigit(json.charAt(end)) || json.charAt(end) == '-')) end++;
        return Integer.parseInt(json.substring(start, end).trim());
    }
}
