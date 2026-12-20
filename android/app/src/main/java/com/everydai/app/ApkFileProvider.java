package com.everydai.app;

import android.content.ContentProvider;
import android.content.ContentValues;
import android.content.Context;
import android.database.Cursor;
import android.net.Uri;
import android.os.ParcelFileDescriptor;

import java.io.File;
import java.io.FileNotFoundException;

/**
 * Zero-AndroidX ContentProvider serving downloaded update APKs strictly from cache/updates/.
 */
public class ApkFileProvider extends ContentProvider {
    public static final String AUTHORITY = "com.everydai.app.apkprovider";

    @Override
    public boolean onCreate() {
        return true;
    }

    @Override
    public ParcelFileDescriptor openFile(Uri uri, String mode) throws FileNotFoundException {
        Context ctx = getContext();
        if (ctx == null || uri == null || uri.getLastPathSegment() == null) {
            throw new FileNotFoundException("Invalid APK URI");
        }
        String safeName = new File(uri.getLastPathSegment()).getName();
        File updatesDir = new File(ctx.getCacheDir(), "updates");
        File apkFile = new File(updatesDir, safeName);
        if (!apkFile.isFile()) {
            throw new FileNotFoundException("APK not found: " + safeName);
        }
        return ParcelFileDescriptor.open(apkFile, ParcelFileDescriptor.MODE_READ_ONLY);
    }

    @Override
    public String getType(Uri uri) {
        return "application/vnd.android.package-archive";
    }

    @Override
    public Cursor query(Uri uri, String[] projection, String selection, String[] selectionArgs, String sortOrder) {
        return null;
    }

    @Override
    public Uri insert(Uri uri, ContentValues values) {
        return null;
    }

    @Override
    public int delete(Uri uri, String selection, String[] selectionArgs) {
        return 0;
    }

    @Override
    public int update(Uri uri, ContentValues values, String selection, String[] selectionArgs) {
        return 0;
    }
}
