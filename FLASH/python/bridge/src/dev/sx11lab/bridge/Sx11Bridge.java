package dev.sx11lab.bridge;

import android.car.Car;
import android.car.VehiclePropertyIds;
import android.car.hardware.CarPropertyValue;
import android.car.hardware.property.CarPropertyManager;
import android.content.Context;
import android.os.Handler;
import android.os.Looper;
import android.os.IBinder;
import android.content.ComponentName;
import android.os.Environment;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.io.PrintStream;
import java.lang.reflect.Method;
import java.util.ArrayList;

import vendor.bicv.hardware.mcuupdate.V1_0.FotaCallBackData;
import vendor.bicv.hardware.mcuupdate.V1_0.IMcuUpdate;
import vendor.bicv.hardware.mcuupdate.V1_0.IUpdateCallback;

/**
 * Tiny bridge for SX11 IPK Lab's Python client.
 *
 * The vendor HIDL interface and Android Car properties are only reachable
 * inside Android. This class is executed temporarily by app_process (shell
 * or root). It exposes a line-oriented JSON
 * protocol on stdin/stdout. All UDS decisions remain in Python.
 */
public final class Sx11Bridge {
    private static final int PROP_RX = 0x2170a634;
    private static final String PREFIX = "@@SX11@@";
    private static final Object OUT = new Object();
    private static final PrintStream STDOUT = System.out;
    private static volatile IMcuUpdate mcu;
    private static volatile CarPropertyManager props;
    private static volatile Car car;

    private static void emit(String json) {
        synchronized (OUT) {
            STDOUT.print(PREFIX);
            STDOUT.print(json);
            STDOUT.print('\n');
            STDOUT.flush();
        }
    }

    private static void emitError(int id, String stage, Throwable error) {
        Throwable cause = error.getCause() != null ? error.getCause() : error;
        emit("{\"event\":\"error\",\"id\":" + id + ",\"stage\":\"" + stage
                + "\",\"message\":" + JSONObject.quote(String.valueOf(cause)) + "}");
    }

    private static Context systemContext() throws Exception {
        Class<?> at = Class.forName("android.app.ActivityThread");
        Method systemMain = at.getDeclaredMethod("systemMain");
        systemMain.setAccessible(true);
        Object thread = systemMain.invoke(null);
        Method getSystemContext = at.getMethod("getSystemContext");
        getSystemContext.setAccessible(true);
        return (Context) getSystemContext.invoke(thread);
    }

    private static byte[] hexToBytes(String text) {
        if ((text.length() & 1) != 0) throw new IllegalArgumentException("odd hex length");
        byte[] out = new byte[text.length() / 2];
        for (int i = 0; i < out.length; i++) {
            out[i] = (byte) Integer.parseInt(text.substring(i * 2, i * 2 + 2), 16);
        }
        return out;
    }

    private static String bytesToHex(byte[] bytes) {
        StringBuilder s = new StringBuilder(bytes.length * 2);
        for (byte b : bytes) s.append(String.format("%02x", b & 0xff));
        return s.toString();
    }

    private static void init(final Context context) throws Exception {
        mcu = IMcuUpdate.getService("default", true);
        if (mcu == null) mcu = IMcuUpdate.getService("legacy", true);
        if (mcu == null) throw new IllegalStateException("IMcuUpdate service unavailable");
        emit("{\"event\":\"hal\",\"ok\":true}");

        Handler handler = new Handler(Looper.getMainLooper());
        car = Car.createCar(context, handler, 5000L, new Car.CarServiceLifecycleListener() {
            @Override
            public void onLifecycleChanged(Car createdCar, boolean ready) {
                if (!ready) {
                    emit("{\"event\":\"car\",\"ok\":false}");
                    return;
                }
                try {
                    final CarPropertyManager manager = (CarPropertyManager) createdCar.getCarManager(Car.PROPERTY_SERVICE);
                    final CarPropertyManager.CarPropertyEventCallback callback =
                        new CarPropertyManager.CarPropertyEventCallback() {
                            @Override
                            public void onChangeEvent(CarPropertyValue value) {
                                if (value == null || value.getPropertyId() != PROP_RX) return;
                                Object v = value.getValue();
                                if (!(v instanceof byte[])) return;
                                emit("{\"event\":\"rx\",\"hex\":\"" + bytesToHex((byte[]) v) + "\"}");
                            }
                            @Override
                            public void onErrorEvent(int propertyId, int area) {
                                emit("{\"event\":\"rx_error\",\"property\":" + propertyId + ",\"area\":" + area + "}");
                            }
                        };
                    boolean registered = manager.registerCallback(callback, PROP_RX, 0.0f);
                    props = manager;
                    emit("{\"event\":\"ready\",\"hal\":true,\"car\":" + registered + "}");
                } catch (Throwable error) {
                    emitError(0, "car", error);
                }
            }
        });
    }

    private static void handle(String line) {
        int id = -1;
        try {
            JSONObject request = new JSONObject(line);
            String cmd = request.optString("cmd", "");
            id = request.optInt("id", -1);
            if ("ping".equals(cmd)) {
                emit("{\"event\":\"pong\",\"id\":" + id + "}");
            } else if ("quit".equals(cmd)) {
                emit("{\"event\":\"bye\",\"id\":" + id + "}");
                System.exit(0);
            } else if ("send".equals(cmd)) {
                final IMcuUpdate service = mcu;
                if (service == null) throw new IllegalStateException("IMcuUpdate not connected");
                int ecu = request.getInt("ecu");
                int fotaId = request.getInt("fotaId");
                boolean broadcast = request.optBoolean("broadcast", false);
                byte[] raw = hexToBytes(request.optString("payload", ""));
                ArrayList<Byte> data = new ArrayList<Byte>(raw.length);
                for (byte b : raw) data.add(b);
                IUpdateCallback callback = new IUpdateCallback.Stub() {
                    @Override public void updateFotaStatus(ArrayList<FotaCallBackData> data, boolean isEnd) {}
                    @Override public void updatePercent(int moduleId, int percent) {}
                    @Override public void updateStatus(int moduleId, int status, int errorCode) {}
                };
                service.startFotaCmd(ecu, fotaId, data, broadcast, callback);
                emit("{\"event\":\"ack\",\"id\":" + id + ",\"ok\":true}");
            } else if ("speed".equals(cmd)) {
                CarPropertyManager manager = props;
                if (manager == null) throw new IllegalStateException("CarPropertyManager not connected");
                float speedMs = manager.getFloatProperty(VehiclePropertyIds.PERF_VEHICLE_SPEED, 0);
                emit("{\"event\":\"speed\",\"id\":" + id + ",\"kmh\":" + (Math.abs(speedMs) * 3.6f) + "}");
            } else {
                throw new IllegalArgumentException("unknown command: " + cmd);
            }
        } catch (Throwable error) {
            emitError(id, "command", error);
        }
    }

    public static void main(String[] args) {
        Looper.prepareMainLooper();
        emit("{\"event\":\"hello\",\"ok\":true,\"version\":\"1.0\"}");
        try {
            Context context = systemContext();
            init(context);
        } catch (Throwable error) {
            emitError(0, "init", error);
            return;
        }
        Thread reader = new Thread(new Runnable() {
            @Override public void run() {
                try {
                    BufferedReader in = new BufferedReader(new InputStreamReader(System.in, "UTF-8"));
                    String line;
                    while ((line = in.readLine()) != null) {
                        line = line.trim();
                        if (!line.isEmpty()) handle(line);
                    }
                    System.exit(0);
                } catch (Throwable error) {
                    emitError(0, "stdin", error);
                    System.exit(2);
                }
            }
        }, "sx11-bridge-stdin");
        reader.setDaemon(true);
        reader.start();
        Looper.loop();
    }
}
