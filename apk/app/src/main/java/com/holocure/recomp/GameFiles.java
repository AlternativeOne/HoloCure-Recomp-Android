package com.holocure.recomp;

import android.content.Context;
import android.net.Uri;
import android.util.Log;

import java.io.BufferedReader;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.zip.ZipEntry;
import java.util.zip.ZipInputStream;

/**
 * Game data files (not in the APK): extracted from the user's itch.io zip, checked
 * against assets/gamefiles.txt and found by native code via HOLOCURE_GAME_DIR.
 * gamefiles.txt lines: "build <label>", then "<stored> <in zip> <size> <sha256|-> <required|optional>".
 */
public final class GameFiles {
    private static final String TAG = "yoyo";
    private static final String MANIFEST = "gamefiles.txt";
    private static final String MARKER = ".installed";

    public static final class Entry {
        public final String dest, src, sha256;
        public final long size;
        public final boolean required;

        Entry(String dest, String src, long size, String sha256, boolean required) {
            this.dest = dest; this.src = src; this.size = size;
            this.sha256 = sha256; this.required = required;
        }
    }

    public static final class Manifest {
        public final String build;
        public final List<Entry> entries;
        final String text;

        Manifest(String build, List<Entry> entries, String text) {
            this.build = build; this.entries = entries; this.text = text;
        }

        public long totalSize() {
            long t = 0;
            for (Entry e : entries) t += e.size;
            return t;
        }
    }

    public interface Progress {
        void onProgress(long done, long total);
    }

    private GameFiles() {}

    public static File dir(Context ctx) {
        return new File(ctx.getNoBackupFilesDir(), "game");
    }

    public static Manifest manifest(Context ctx) throws IOException {
        StringBuilder text = new StringBuilder();
        String build = "?";
        List<Entry> entries = new ArrayList<>();
        try (BufferedReader r = new BufferedReader(new InputStreamReader(
                ctx.getAssets().open(MANIFEST), StandardCharsets.UTF_8))) {
            String line;
            while ((line = r.readLine()) != null) {
                text.append(line).append('\n');
                line = line.trim();
                if (line.isEmpty() || line.startsWith("#")) continue;
                if (line.startsWith("build ")) { build = line.substring(6).trim(); continue; }
                String[] f = line.split("\\s+");
                if (f.length != 5) throw new IOException("bad manifest line: " + line);
                entries.add(new Entry(f[0], f[1], Long.parseLong(f[2]), f[3],
                                      f[4].equals("required")));
            }
        }
        return new Manifest(build, entries, text.toString());
    }

    /** True when the files of this APK's game build are in place. */
    public static boolean installed(Context ctx) {
        try {
            Manifest m = manifest(ctx);
            File d = dir(ctx);
            File marker = new File(d, MARKER);
            if (!marker.isFile() || !readText(marker).equals(m.text)) return false;
            for (Entry e : m.entries) {
                File f = new File(d, e.dest);
                if (e.required && (!f.isFile() || f.length() != e.size)) return false;
            }
            return true;
        } catch (IOException e) {
            Log.w(TAG, "GameFiles.installed: " + e);
            return false;
        }
    }

    /** Replaces the game folder with files from {@code zip}; throws a user-readable message on a wrong build. */
    public static void install(Context ctx, Uri zip, Progress progress) throws IOException {
        Manifest m = manifest(ctx);
        File root = ctx.getNoBackupFilesDir();
        File dest = dir(ctx);
        File tmp = new File(root, "game.new");
        File old = new File(root, "game.old");
        deleteTree(tmp);
        deleteTree(old);

        long need = m.totalSize() + (64L << 20);
        if (root.getUsableSpace() < need && dest.exists()) {
            // not enough room to keep the old copy while extracting
            deleteTree(dest);
        }
        if (root.getUsableSpace() < need) {
            throw new IOException(String.format(Locale.US,
                    "Not enough free storage: need about %d MB, %d MB free.",
                    need >> 20, root.getUsableSpace() >> 20));
        }
        if (!tmp.mkdirs()) throw new IOException("Cannot create " + tmp);

        Map<String, Entry> wanted = new HashMap<>();
        for (Entry e : m.entries) wanted.put(e.src.toLowerCase(Locale.US), e);
        Map<String, String> got = new HashMap<>();   // dest -> sha256
        long total = m.totalSize();
        long[] done = {0};

        InputStream raw = ctx.getContentResolver().openInputStream(zip);
        if (raw == null) throw new IOException("Cannot open the selected file.");
        try (ZipInputStream zin = new ZipInputStream(raw)) {
            ZipEntry ze;
            byte[] buf = new byte[1 << 20];
            boolean any = false;
            while ((ze = zin.getNextEntry()) != null) {
                any = true;
                if (ze.isDirectory()) continue;
                String name = ze.getName().replace('\\', '/');
                String base = name.substring(name.lastIndexOf('/') + 1).toLowerCase(Locale.US);
                Entry e = wanted.get(base);
                if (e == null || got.containsKey(e.dest)) continue;

                MessageDigest md = sha256();
                try (OutputStream out = new FileOutputStream(new File(tmp, e.dest))) {
                    int n;
                    while ((n = zin.read(buf)) > 0) {
                        out.write(buf, 0, n);
                        md.update(buf, 0, n);
                        done[0] += n;
                        if (progress != null) progress.onProgress(Math.min(done[0], total), total);
                    }
                }
                got.put(e.dest, hex(md.digest()));
                Log.i(TAG, "GameFiles: extracted " + name + " -> " + e.dest);
            }
            if (!any) throw new IOException("That file is not a zip archive.");
        } catch (IOException ex) {
            deleteTree(tmp);
            throw ex;
        }

        // check the build before touching the current install
        List<String> missing = new ArrayList<>();
        List<String> wrong = new ArrayList<>();
        for (Entry e : m.entries) {
            String h = got.get(e.dest);
            if (h == null) {
                if (e.required) missing.add(e.src);
            } else if (!e.sha256.equals("-") && !e.sha256.equalsIgnoreCase(h)) {
                wrong.add(e.src);
            }
        }
        if (!missing.isEmpty() || !wrong.isEmpty()) {
            deleteTree(tmp);
            StringBuilder msg = new StringBuilder();
            if (!missing.isEmpty())
                msg.append("This zip does not contain ").append(join(missing)).append(". ");
            if (!wrong.isEmpty())
                msg.append("This zip is a different HoloCure version (")
                   .append(join(wrong)).append(" differ). ");
            msg.append("This port needs the Windows zip of build ").append(m.build).append('.');
            throw new IOException(msg.toString());
        }

        writeText(new File(tmp, MARKER), m.text);
        if (dest.exists() && !dest.renameTo(old)) {
            deleteTree(tmp);
            throw new IOException("Cannot replace the old game files.");
        }
        if (!tmp.renameTo(dest)) {
            old.renameTo(dest);
            deleteTree(tmp);
            throw new IOException("Cannot move the game files into place.");
        }
        deleteTree(old);
    }

    // ------------------------------------------------------------------

    private static MessageDigest sha256() throws IOException {
        try {
            return MessageDigest.getInstance("SHA-256");
        } catch (Exception e) {
            throw new IOException("SHA-256 unavailable", e);
        }
    }

    private static String join(List<String> xs) {
        StringBuilder s = new StringBuilder();
        for (String x : xs) {
            if (s.length() > 0) s.append(", ");
            s.append(x);
        }
        return s.toString();
    }

    private static String hex(byte[] b) {
        StringBuilder s = new StringBuilder(b.length * 2);
        for (byte x : b) s.append(String.format(Locale.US, "%02x", x & 0xff));
        return s.toString();
    }

    private static String readText(File f) throws IOException {
        byte[] b = new byte[(int) f.length()];
        try (InputStream in = new FileInputStream(f)) {
            int off = 0, n;
            while (off < b.length && (n = in.read(b, off, b.length - off)) > 0) off += n;
        }
        return new String(b, StandardCharsets.UTF_8);
    }

    private static void writeText(File f, String s) throws IOException {
        try (OutputStream out = new FileOutputStream(f)) {
            out.write(s.getBytes(StandardCharsets.UTF_8));
        }
    }

    static void deleteTree(File f) {
        if (!f.exists()) return;
        File[] kids = f.listFiles();
        if (kids != null) for (File k : kids) deleteTree(k);
        f.delete();
    }
}
