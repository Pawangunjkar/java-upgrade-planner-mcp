package com.acme.shop.common;

public class LegacyResource {
    private boolean closed = false;

    public void close() {
        closed = true;
    }

    @Override
    protected void finalize() throws Throwable {
        try {
            closed = true;
        } finally {
            super.finalize();
        }
    }

    public boolean isClosed() {
        return closed;
    }
}
