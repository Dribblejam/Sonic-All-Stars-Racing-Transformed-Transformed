// Dump every function and instruction of the current program to TSV for offline analysis.
// Run headless as a post/process script:  -postScript ExportListing.java <out_dir>
//
// functions.tsv:    entry  name  source  thumb  thunk  external  body_bytes  ranges(start-end;...)
// instructions.tsv: addr  len  thumb  func_entry  flow  mnemonic  text  refs(type@addr,...)
// data_in_text.tsv: addr  len  datatype  (defined data inside executable blocks)
//@category Export

import java.io.*;
import java.math.BigInteger;

import ghidra.app.script.GhidraScript;
import ghidra.program.model.address.*;
import ghidra.program.model.lang.Register;
import ghidra.program.model.listing.*;
import ghidra.program.model.mem.MemoryBlock;
import ghidra.program.model.symbol.Reference;

public class ExportListing extends GhidraScript {

	private Register tmode;

	private String thumb(Address a) {
		if (tmode == null) {
			return "?";
		}
		BigInteger v = currentProgram.getProgramContext().getValue(tmode, a, false);
		if (v == null) {
			return "?";
		}
		return v.signum() != 0 ? "1" : "0";
	}

	private static String hex(Address a) {
		return String.format("%08x", a.getOffset());
	}

	@Override
	protected void run() throws Exception {
		String[] args = getScriptArgs();
		File out = new File(args.length > 0 ? args[0] : ".");
		out.mkdirs();
		tmode = currentProgram.getRegister("TMode");
		FunctionManager fm = currentProgram.getFunctionManager();
		Listing listing = currentProgram.getListing();

		try (PrintWriter w = new PrintWriter(new BufferedWriter(
			new FileWriter(new File(out, "functions.tsv")), 1 << 20))) {
			w.println("entry\tname\tsource\tthumb\tthunk\texternal\tbody_bytes\tranges");
			for (Function f : fm.getFunctions(true)) {
				monitor.checkCancelled();
				StringBuilder r = new StringBuilder();
				for (AddressRange ar : f.getBody()) {
					if (r.length() > 0) {
						r.append(';');
					}
					r.append(hex(ar.getMinAddress())).append('-').append(hex(ar.getMaxAddress()));
				}
				w.println(hex(f.getEntryPoint()) + "\t" + f.getName(true) + "\t" +
					f.getSymbol().getSource() + "\t" + thumb(f.getEntryPoint()) + "\t" +
					(f.isThunk() ? 1 : 0) + "\t" + (f.isExternal() ? 1 : 0) + "\t" +
					f.getBody().getNumAddresses() + "\t" + r);
			}
		}

		long n = 0;
		try (PrintWriter w = new PrintWriter(new BufferedWriter(
			new FileWriter(new File(out, "instructions.tsv")), 1 << 22))) {
			w.println("addr\tlen\tthumb\tfunc\tflow\tmnemonic\ttext\trefs");
			for (Instruction ins : listing.getInstructions(true)) {
				if ((++n & 0xFFFF) == 0) {
					monitor.checkCancelled();
					monitor.setMessage("instructions: " + n);
				}
				Address a = ins.getAddress();
				Function f = fm.getFunctionContaining(a);
				StringBuilder refs = new StringBuilder();
				for (Reference ref : ins.getReferencesFrom()) {
					if (refs.length() > 0) {
						refs.append(',');
					}
					refs.append(ref.getReferenceType().getName()).append('@')
						.append(ref.getToAddress().toString());
				}
				w.println(hex(a) + "\t" + ins.getLength() + "\t" + thumb(a) + "\t" +
					(f == null ? "-" : hex(f.getEntryPoint())) + "\t" +
					ins.getFlowType().getName() + "\t" + ins.getMnemonicString() + "\t" +
					ins.toString().replace('\t', ' ') + "\t" + refs);
			}
		}

		try (PrintWriter w = new PrintWriter(new BufferedWriter(
			new FileWriter(new File(out, "data_in_text.tsv"))))) {
			w.println("addr\tlen\tdatatype");
			for (MemoryBlock b : currentProgram.getMemory().getBlocks()) {
				if (!b.isExecute()) {
					continue;
				}
				AddressSet set = new AddressSet(b.getStart(), b.getEnd());
				for (Data d : listing.getDefinedData(set, true)) {
					w.println(hex(d.getAddress()) + "\t" + d.getLength() + "\t" +
						d.getDataType().getName());
				}
			}
		}
		println("ExportListing: wrote " + n + " instructions to " + out.getAbsolutePath());
	}
}
