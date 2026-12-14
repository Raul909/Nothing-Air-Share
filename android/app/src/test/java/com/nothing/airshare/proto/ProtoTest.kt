package com.nothing.airshare.proto

import org.json.JSONObject
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Assume.assumeTrue
import org.junit.Test
import java.io.ByteArrayInputStream
import java.io.ByteArrayOutputStream
import java.io.File
import java.math.BigInteger
import java.net.InetAddress
import java.net.ServerSocket
import java.net.Socket
import java.util.Random
import java.util.concurrent.Callable
import java.util.concurrent.Executors
import java.util.concurrent.Future
import java.util.concurrent.TimeUnit

/**
 * The vectors below are the same ones tests/test_proto.py checks against the Mac's
 * implementation, so passing here means the phone and the Mac agree byte for byte.
 */
class ProtoTest {
    private val pin = "482915"
    private val x = BigInteger("11".repeat(32), 16)
    private val y = BigInteger("22".repeat(32), 16)

    private fun sha(bytes: ByteArray) = Proto.hex(java.security.MessageDigest.getInstance("SHA-256").digest(bytes))
    private fun sha(v: BigInteger) = sha(Proto.elementBytes(v))

    private class Vector(val clientHello: ByteArray, val serverHello: ByteArray, val shared: BigInteger, val keys: Proto.Keys)

    private fun vectorHandshake(): Vector {
        val s = Proto.pinSecret(pin)
        val ch = Proto.MAGIC + byteArrayOf(2, 1) + Proto.elementBytes(Proto.clientElement(s, x))
        val sh = Proto.MAGIC + byteArrayOf(2, 0) + Proto.elementBytes(Proto.serverElement(s, y))
        val shared = Proto.serverElement(s, y).multiply(s.nWInv).mod(Proto.P).modPow(x, Proto.P)
        return Vector(ch, sh, shared, Proto.deriveKeys(s, ch, sh, shared))
    }

    @Test fun groupAndGenerators() {
        assertEquals(2048, Proto.P.bitLength())
        assertEquals(BigInteger.ONE, Proto.G.modPow(Proto.Q, Proto.P))
        assertTrue(Proto.validElement(Proto.M) && Proto.validElement(Proto.N))
        assertEquals("cb003b0d7c83f97df194dad5ac9fc0f30deee77588306d29da1c942acc889592", sha(Proto.M))
        assertEquals("5ff0697d72b80dee47b2f54dfcba54afe0a6e5c5fb12e68b0de7468b263b65ae", sha(Proto.N))
    }

    @Test fun pinScalarVector() {
        assertEquals("400ca1ca09eace9d8b93523f83f80a3701dba2cb83be58f9ffa430bebd1b2de5", sha(Proto.pinSecret(pin).wBytes))
    }

    @Test fun sharesKeysAndProofVectors() {
        val v = vectorHandshake()
        assertEquals("062af83692366a871828363733e2cd04a693d4d8efa7c6313b5640923402fb61", sha(v.clientHello))
        assertEquals("4ccc6aa9739efb54700f34b0638067711af70c043febd5dcb4072cf93c32766f", sha(v.serverHello))
        assertEquals(Proto.G.modPow(x.multiply(y), Proto.P), v.shared)  // both sides agree
        assertEquals("f33967491b99ecccbf10d9e8bf48e2317680e6cdaba689e1337fef1127a17369", sha(v.shared))
        assertEquals("980ff711793607239842377f9bffc9a93519eb29d00264092d8a75f0bcc3cce7", Proto.hex(v.keys.c2s))
        assertEquals("bc6f121c72c4231aa518a203efd50838ae9ca34cdcfe1ea5ef72c0ad2e0d27c6", Proto.hex(v.keys.s2c))
        val cp = Proto.hmac(v.keys.confirmClient, v.clientHello, v.serverHello)
        assertEquals("224972d4ba8c8f18825d454db4afc0d4602be7ebd913144540baf67adc5e64f8", Proto.hex(cp))
        assertEquals("5d5bc497e7b46d538ae3642c6e6d18f674c046ca9953f005e8313189fc556d3d",
            Proto.hex(Proto.hmac(v.keys.confirmServer, v.clientHello, v.serverHello, cp)))
    }

    @Test fun frameVector() {
        val keys = vectorHandshake().keys
        loopback { client, server ->
            val wire = ByteArrayOutputStream()
            val channel = SecureChannel(client, java.io.DataInputStream(client.getInputStream()), wire, keys.c2s, keys.s2c)
            channel.send(Proto.FRAME_JSON, "{\"type\":\"ping\"}".toByteArray())
            assertEquals(
                "00000020f3eb08292cf4201abeefdad2232793fc93080f034fb651a46c995d1de3b2440e",
                Proto.hex(wire.toByteArray()),
            )
            server.close()
        }
    }

    /**
     * A fake server that guessed the PIN wrong captures the client's proof. Even
     * with its own scalar it can't confirm any PIN offline — not even the right one.
     */
    @Test fun capturedHandshakeCannotBeCheckedOffline() {
        val rogueY = BigInteger("1234567890abcdef".repeat(8), 16).mod(Proto.Q)
        loopback { client, server ->
            val pool = Executors.newSingleThreadExecutor()
            val captured = pool.submit(Callable {
                val input = java.io.DataInputStream(server.getInputStream())
                val ch = ByteArray(Proto.HELLO_LEN).also { input.readFully(it) }
                val sh = Proto.MAGIC + byteArrayOf(2, 0) + Proto.elementBytes(Proto.serverElement(Proto.pinSecret("000000"), rogueY))
                server.getOutputStream().write(sh)
                val proof = ByteArray(Proto.PROOF_LEN).also { input.readFully(it) }
                server.getOutputStream().write(byteArrayOf(Proto.STATUS_BAD_AUTH.toByte()) + ByteArray(32))
                Triple(ch, sh, proof)
            })
            try {
                Proto.clientHandshake(client, Proto.pinSecret(pin), Proto.PURPOSE_SESSION)
                fail("handshake with a rogue server succeeded")
            } catch (e: AuthException) {
                // expected
            }
            val (ch, sh, proof) = captured.get(10, TimeUnit.SECONDS)
            val xElem = BigInteger(1, ch.copyOfRange(6, Proto.HELLO_LEN))
            for (candidate in listOf(pin, "000000", "123456")) {
                val s = Proto.pinSecret(candidate)
                val shared = xElem.multiply(s.mWInv).mod(Proto.P).modPow(rogueY, Proto.P)
                val keys = Proto.deriveKeys(s, ch, sh, shared)
                assertTrue(candidate, !Proto.hmac(keys.confirmClient, ch, sh).contentEquals(proof))
            }
            pool.shutdown()
        }
    }

    @Test fun invalidKeySharesRejected() {
        for (bad in listOf(BigInteger.ZERO, BigInteger.ONE, Proto.P.subtract(BigInteger.ONE))) {
            loopback { client, server ->
                client.getOutputStream().write(Proto.MAGIC + byteArrayOf(2, 2) + Proto.elementBytes(bad))
                try {
                    Proto.serverHandshake(server, Proto.pinSecret(pin))
                    fail("invalid share $bad accepted")
                } catch (e: AuthException) {
                    // expected
                }
            }
        }
    }

    @Test fun slowHandshakeIsCutOff() {
        Proto.handshakeTimeoutMs = 1_000
        try {
            loopback { client, server ->
                val dribbler = Thread {
                    try {
                        for (b in Proto.MAGIC + byteArrayOf(2, 2) + ByteArray(Proto.ELEMENT_LEN)) {
                            Thread.sleep(200)
                            client.getOutputStream().write(byteArrayOf(b))
                        }
                    } catch (_: Exception) {
                    }
                }.apply { isDaemon = true; start() }
                try {
                    Proto.serverHandshake(server, Proto.pinSecret(pin))
                    fail("a dribbling client kept the handshake open")
                } catch (e: java.net.SocketTimeoutException) {
                    // expected
                }
                dribbler.interrupt()
            }
        } finally {
            Proto.handshakeTimeoutMs = Proto.HANDSHAKE_TIMEOUT_MS
        }
    }

    @Test fun handshakeAndMessagesBothWays() {
        val (client, server) = handshake(pin, pin)
        client.sendJson(JSONObject().put("type", "hello").put("name", "Phone ✓"))
        assertEquals("Phone ✓", server.recvJson().getString("name"))
        val big = "x".repeat(200_000)
        val pool = Executors.newSingleThreadExecutor()
        val sending = pool.submit { server.sendJson(JSONObject().put("data", big)) }
        assertEquals(big, client.recvJson().getString("data"))
        sending.get(5, TimeUnit.SECONDS)
        client.send(Proto.FRAME_MOVE, java.nio.ByteBuffer.allocate(8).putFloat(1.5f).putFloat(-2f).array())
        val frame = server.recv()
        assertEquals(Proto.FRAME_MOVE, frame.type)
        val buf = java.nio.ByteBuffer.wrap(frame.buffer, frame.offset, frame.length)
        assertEquals(1.5f, buf.float)
        assertEquals(-2f, buf.float)
        client.close(); server.close(); pool.shutdown()
    }

    @Test fun wrongPinFailsOnBothSides() {
        val errors = handshakeErrors("111111", "222222")
        assertTrue(errors.first is AuthException)
        assertTrue(errors.second is AuthException)
    }

    @Test fun unpairedServerRejectsEveryone() {
        val errors = handshakeErrors(pin, null)
        assertTrue(errors.first is AuthException)
    }

    @Test fun busyServer() {
        val errors = handshakeErrors(pin, pin, busy = true)
        assertTrue(errors.first is BusyException)
        assertTrue(errors.second is BusyException)
    }

    @Test fun legacyClientRejected() {
        loopback { client, server ->
            val legacy = "{\"senderName\":\"old\"}".toByteArray()
            val out = java.io.DataOutputStream(client.getOutputStream())
            out.writeInt(legacy.size); out.write(legacy); out.flush()
            try {
                Proto.serverHandshake(server, Proto.pinSecret(pin))
                fail("legacy client accepted")
            } catch (e: VersionException) {
                // expected
            }
        }
    }

    @Test fun legacyServerHangsUp() {
        loopback { client, server ->
            val pool = Executors.newSingleThreadExecutor()
            pool.submit { server.getInputStream().read(ByteArray(4)); server.close() }
            try {
                Proto.clientHandshake(client, Proto.pinSecret(pin), Proto.PURPOSE_SESSION)
                fail("handshake with a legacy server succeeded")
            } catch (e: PeerClosedException) {
                // expected
            }
            pool.shutdown()
        }
    }

    @Test fun tamperedAndReplayedFramesRejected() {
        // Capture the exact bytes a frame produces, then deliver them twice
        // (replay) and once modified (tamper).
        val keys = vectorHandshake().keys
        val wire = ByteArrayOutputStream()
        loopback { a, _ ->
            val writer = SecureChannel(a, java.io.DataInputStream(a.getInputStream()), wire, keys.c2s, keys.s2c)
            writer.sendJson(JSONObject().put("type", "mouse_click"))
        }
        val frame = wire.toByteArray()
        fun reader(bytes: ByteArray): SecureChannel {
            val (a, b) = socketPair()
            a.getOutputStream().write(bytes); a.getOutputStream().flush(); a.shutdownOutput()
            return SecureChannel(b, java.io.DataInputStream(b.getInputStream()), b.getOutputStream(), keys.s2c, keys.c2s)
        }
        assertEquals("mouse_click", reader(frame).recvJson().getString("type"))
        val replay = reader(frame + frame)
        replay.recv()
        expectProtocolError { replay.recv() }
        val tampered = frame.copyOf().also { it[10] = (it[10].toInt() xor 1).toByte() }
        expectProtocolError { reader(tampered).recv() }
        expectProtocolError { reader(byteArrayOf(0x7f, 0, 0, 0)).recv() }
    }

    @Test fun fileTransferRoundTrip() {
        val payload = ByteArray(Proto.FILE_CHUNK * 3 + 77).also { Random(1).nextBytes(it) }
        val (result, received, error) = transfer(payload, payload.size.toLong())
        assertTrue(result.toString(), result is Proto.TransferResult && result.ok)
        assertArrayEquals(payload, received)
        assertEquals(null, error)
    }

    @Test fun shortSourceAborts() {
        val (result, _, error) = transfer(ByteArray(10), 50)
        assertTrue(result is ProtocolException)
        assertTrue(error is ProtocolException)
    }

    @Test fun growingSourceAborts() {
        val (result, _, error) = transfer(ByteArray(60), 50)
        assertTrue(result is ProtocolException)
        assertTrue(error is ProtocolException)
    }

    /**
     * Live interop with the Mac implementation: run with
     *   NAS_INTEROP_PYTHON=/path/to/python-with-cryptography ./gradlew test
     * It starts tests/interop_peer.py as the peer in both directions.
     */
    @Test fun interopWithPython() {
        val python = System.getenv("NAS_INTEROP_PYTHON")
        assumeTrue("set NAS_INTEROP_PYTHON to run the interop test", !python.isNullOrEmpty())
        val script = generateSequence(File("").absoluteFile) { it.parentFile }
            .map { File(it, "tests/interop_peer.py") }.firstOrNull { it.exists() }
            ?: error("tests/interop_peer.py not found")
        val payload = ByteArray(700_000).also { Random(7).nextBytes(it) }

        // 1. Python is the Mac (server); Kotlin is the phone (client).
        ServerSocket(0, 1, InetAddress.getLoopbackAddress()).use { probe -> probe.localPort }.let { port ->
            val proc = ProcessBuilder(python, script.path, "server", port.toString(), pin).redirectErrorStream(true).start()
            try {
                val ready = proc.inputStream.bufferedReader().readLine()
                assertEquals("READY", ready)
                Socket(InetAddress.getLoopbackAddress(), port).use { s ->
                    val ch = Proto.clientHandshake(s, Proto.pinSecret(pin), Proto.PURPOSE_SESSION)
                    ch.sendJson(JSONObject().put("type", "hello").put("name", "kotlin"))
                    assertEquals("python", ch.recvJson().getString("name"))
                }
                Socket(InetAddress.getLoopbackAddress(), port).use { s ->
                    val ch = Proto.clientHandshake(s, Proto.pinSecret(pin), Proto.PURPOSE_FILE)
                    val res = Proto.sendFile(ch, ByteArrayInputStream(payload), "k.bin", payload.size.toLong(), "kotlin")
                    assertTrue(res.toString(), res.ok)
                    assertEquals(Proto.hex(java.security.MessageDigest.getInstance("SHA-256").digest(payload)), res.detail)
                }
                Socket(InetAddress.getLoopbackAddress(), port).use { s ->
                    try {
                        Proto.clientHandshake(s, Proto.pinSecret("999999"), Proto.PURPOSE_SESSION)
                        fail("wrong PIN accepted by python")
                    } catch (e: AuthException) {
                        // expected
                    }
                }
            } finally {
                proc.destroy()
            }
        }

        // 2. Kotlin is the phone's file server; Python is the Mac sending a file.
        ServerSocket(0, 1, InetAddress.getLoopbackAddress()).use { server ->
            val proc = ProcessBuilder(python, script.path, "client", server.localPort.toString(), pin)
                .redirectErrorStream(true).start()
            try {
                server.accept().use { s ->
                    val (ch, purpose) = Proto.serverHandshake(s, Proto.pinSecret(pin))
                    assertEquals(Proto.PURPOSE_FILE, purpose)
                    val offer = ch.recvJson()
                    assertEquals("p.bin", offer.getString("name"))
                    ch.sendJson(JSONObject().put("type", "accept"))
                    val out = ByteArrayOutputStream()
                    val sha = Proto.receiveFileData(ch, offer.getLong("size"), out)
                    ch.sendJson(JSONObject().put("type", "saved").put("name", sha))
                    assertEquals(offer.getLong("size"), out.size().toLong())
                }
                val output = proc.inputStream.bufferedReader().readText()
                assertTrue(output, proc.waitFor(10, TimeUnit.SECONDS) && proc.exitValue() == 0)
                assertTrue(output, output.contains("SENT OK"))
            } finally {
                proc.destroy()
            }
        }
    }

    // ── helpers ──────────────────────────────────────────────────────────────

    private fun socketPair(): Pair<Socket, Socket> {
        ServerSocket(0, 1, InetAddress.getLoopbackAddress()).use { ss ->
            val a = Socket(InetAddress.getLoopbackAddress(), ss.localPort)
            return Pair(a, ss.accept())
        }
    }

    private fun loopback(block: (Socket, Socket) -> Unit) {
        val (a, b) = socketPair()
        try { block(a, b) } finally { a.close(); b.close() }
    }

    private fun expectProtocolError(block: () -> Unit) {
        try {
            block()
            fail("expected ProtocolException")
        } catch (e: ProtocolException) {
            // expected
        }
    }

    private fun handshake(clientPin: String, serverPin: String): Pair<SecureChannel, SecureChannel> {
        val (a, b) = socketPair()
        val pool = Executors.newSingleThreadExecutor()
        val server: Future<SecureChannel> = pool.submit(Callable {
            Proto.serverHandshake(b, Proto.pinSecret(serverPin), setOf(Proto.PURPOSE_SESSION, Proto.PURPOSE_FILE)).first
        })
        val client = Proto.clientHandshake(a, Proto.pinSecret(clientPin), Proto.PURPOSE_SESSION)
        pool.shutdown()
        return Pair(client, server.get(5, TimeUnit.SECONDS))
    }

    private fun handshakeErrors(clientPin: String, serverPin: String?, busy: Boolean = false): Pair<Throwable?, Throwable?> {
        val (a, b) = socketPair()
        val pool = Executors.newSingleThreadExecutor()
        val server = pool.submit(Callable<Throwable?> {
            try {
                Proto.serverHandshake(b, serverPin?.let { Proto.pinSecret(it) }, setOf(Proto.PURPOSE_SESSION), busy)
                null
            } catch (e: Exception) { e }
        })
        val clientError = try {
            Proto.clientHandshake(a, Proto.pinSecret(clientPin), Proto.PURPOSE_SESSION); null
        } catch (e: Exception) { e }
        val serverError = server.get(5, TimeUnit.SECONDS)
        pool.shutdown(); a.close(); b.close()
        return Pair(clientError, serverError)
    }

    /** Returns (sender result or exception, bytes received, receiver exception). */
    private fun transfer(source: ByteArray, declaredSize: Long): Triple<Any?, ByteArray, Throwable?> {
        val (a, b) = socketPair()
        val pool = Executors.newSingleThreadExecutor()
        val out = ByteArrayOutputStream()
        val receiver = pool.submit(Callable<Throwable?> {
            try {
                val (ch, _) = Proto.serverHandshake(b, Proto.pinSecret(pin))
                val offer = ch.recvJson()
                ch.sendJson(JSONObject().put("type", "accept"))
                try {
                    Proto.receiveFileData(ch, offer.getLong("size"), out)
                    ch.sendJson(JSONObject().put("type", "saved").put("name", offer.getString("name")))
                    null
                } catch (e: ProtocolException) {
                    ch.sendJson(JSONObject().put("type", "error").put("reason", e.message)); e
                }
            } catch (e: Exception) { e }
        })
        val result: Any? = try {
            val ch = Proto.clientHandshake(a, Proto.pinSecret(pin), Proto.PURPOSE_FILE)
            Proto.sendFile(ch, ByteArrayInputStream(source), "f.bin", declaredSize, "test")
        } catch (e: Exception) { e }
        val error = receiver.get(10, TimeUnit.SECONDS)
        pool.shutdown(); a.close(); b.close()
        return Triple(result, out.toByteArray(), error)
    }
}
