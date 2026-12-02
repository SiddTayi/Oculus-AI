# Host unit tests for the pure C++ core (no Arduino toolchain needed).
#   make test          build + run
# doctest.h (MIT, single header) is fetched on first use into build/ (gitignored).
CXX ?= c++
CXXFLAGS ?= -std=c++11 -Wall -Wextra -Wpedantic -O1 -g
SRC := ..
BUILD := build
DOCTEST_URL := https://raw.githubusercontent.com/doctest/doctest/v2.4.11/doctest/doctest.h
CORE := $(SRC)/protocol.cpp $(SRC)/motion.cpp $(SRC)/controller.cpp

.PHONY: test clean
test: $(BUILD)/run_tests
	$(BUILD)/run_tests

$(BUILD)/doctest.h:
	mkdir -p $(BUILD)
	curl -fsSL -o $@ $(DOCTEST_URL)

$(BUILD)/vectors_gen.h: vectors.json gen_vectors.py
	mkdir -p $(BUILD)
	python3 gen_vectors.py vectors.json $@

# doctest's main lives in main.cpp so it compiles once.
$(BUILD)/main.o: main.cpp $(BUILD)/doctest.h
	$(CXX) $(CXXFLAGS) -I$(BUILD) -c -o $@ main.cpp

$(BUILD)/run_tests: $(BUILD)/main.o test_protocol.cpp test_motion.cpp $(CORE) $(BUILD)/vectors_gen.h $(wildcard $(SRC)/*.h)
	$(CXX) $(CXXFLAGS) -I$(BUILD) -I$(SRC) -o $@ $(BUILD)/main.o test_protocol.cpp test_motion.cpp $(CORE)

clean:
	rm -rf $(BUILD)
